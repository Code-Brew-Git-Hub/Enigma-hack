"""Durable intent-before-network journal. No bearer tokens or SMS codes on disk."""

import hashlib
import json
import os
import sqlite3
import logging
from pathlib import Path
from time import time
from uuid import uuid4

import httpx

from .billing import stand
from .contracts import ServiceOfferCard

audit = logging.getLogger("uvicorn.error").getChild("enigma.operations")


class OperationStore:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL,
                state TEXT NOT NULL, data TEXT NOT NULL, expires REAL NOT NULL)""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def create(self, owner, kind, data, *, key=None, expires=None):
        key = key or uuid4().hex
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO operations VALUES (?,?,?,?,?,?)",
                       (key, owner, kind, "offered", json.dumps(data, ensure_ascii=False), expires or time() + 300))
        return key

    def get(self, key, owner):
        with self.connect() as db:
            row = db.execute("SELECT * FROM operations WHERE id=? AND owner=?", (key, owner)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["data"] = json.loads(row["data"])
        return result

    def transition(self, key, owner, expected, state, data=None):
        with self.connect() as db:
            if data is None:
                cursor = db.execute("UPDATE operations SET state=? WHERE id=? AND owner=? AND state=?",
                                    (state, key, owner, expected))
            else:
                cursor = db.execute("UPDATE operations SET state=?,data=? WHERE id=? AND owner=? AND state=?",
                                    (state, json.dumps(data, ensure_ascii=False), key, owner, expected))
            return cursor.rowcount == 1

    def claim_service_guard(self, key, owner, offer_id, offer_owner):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            guard = db.execute("SELECT state, data FROM operations WHERE id=? AND owner=?", (key, owner)).fetchone()
            if guard and guard["state"] == "unknown":
                previous = json.loads(guard["data"])
                expired = db.execute(
                    "UPDATE operations SET state='expired' WHERE id=? AND owner=? AND kind='service' "
                    "AND state IN ('code_required', 'invalid_code', 'expired') AND expires<=?",
                    (previous.get("offer_id"), previous.get("owner"), time()),
                )
                if not expired.rowcount:
                    return False
            data = json.dumps({"offer_id": offer_id, "owner": offer_owner})
            db.execute(
                "INSERT INTO operations VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET state=excluded.state, data=excluded.data",
                (key, owner, "service_guard", "unknown", data, time()),
            )
            return True


def store():
    # Persistent volume in Compose; intentionally separate from dialogue reset.
    return OperationStore(os.getenv("ENIGMA_STATE_DB", ".state/operations.sqlite3"))


ALLOWED_SERVICES = {1244, 1740, 1249, 2027, 5, 113, 2101}
SERVICE_REJECTED = {10200, 10201, 10202, 10203}
CODE_CLOSED = {10210, 10211, 10212}


def service_error_code(status, result):
    if not 400 <= status < 500 or not isinstance(result, dict):
        return None
    error = result.get("error")
    code = error.get("code") if isinstance(error, dict) else result.get("code")
    if type(code) is int:
        return code
    if isinstance(code, str) and code in {"10200", "10201", "10202", "10203", "10210", "10211", "10212", "10213"}:
        return int(code)
    return None


def catalog(profile):
    values = profile.get("available_services")
    if not isinstance(values, list):
        return []
    result = []
    for service in values:
        if not isinstance(service, dict) or type(service.get("id")) is not int or service["id"] not in ALLOWED_SERVICES:
            continue
        price = stand.money(service.get("price_rub"), "rub")
        if price is None or price < 0 or any(not isinstance(service.get(k), str) or not 0 < len(service[k]) <= 2000
                                            for k in ("name", "period", "conditions")):
            continue
        for action in ("activate", "deactivate"):
            if service.get("can_" + action) is True and type(service.get("is_active")) is bool:
                if service["is_active"] != (action == "deactivate"):
                    continue
                result.append({"service_id": service["id"], "name": service["name"], "action": action,
                               "price_kopecks": price, "period": service["period"], "conditions": service["conditions"]})
    return result


def offer(session, owner, service_id, action):
    matches = [s for s in catalog(session.profile) if s["service_id"] == service_id and s["action"] == action]
    if len(matches) != 1:
        return None
    data = matches[0]
    key = store().create(owner, "service", data)
    return ServiceOfferCard(offer_id=key, **{k: v for k, v in data.items() if k != "service_id"})


async def post(session, path, body):
    """Never retry a side effect, even on timeout or cancellation."""
    async with stand.client() as connection:
        response = await connection.post(path, headers={"Authorization": session.authorization}, json=body)
        if len(response.content) > 65536:
            raise stand.StandUnavailable()
        return response.status_code, response.json()


async def service_step(session, owner, offer_id, *, code=None, cancel=False):
    journal = store()
    row = journal.get(offer_id, owner)
    if not row or row["kind"] != "service":
        return None
    state, data = row["state"], row["data"]
    guard_owner = "stand:" + session.subscriber
    guard_id = hashlib.sha256(f"{guard_owner}:service:{data['service_id']}".encode()).hexdigest()
    if cancel:
        if state in ("offered", "code_required", "invalid_code"):
            cancelled = journal.transition(offer_id, owner, state, "cancelled")
            if cancelled and state != "offered":
                journal.transition(guard_id, guard_owner, "unknown", "done")
        return public_state(journal.get(offer_id, owner))
    if row["expires"] <= time() and state in ("offered", "code_required", "invalid_code"):
        journal.transition(offer_id, owner, state, "expired")
        return public_state(journal.get(offer_id, owner))
    if code is None and state == "offered":
        # Compare all displayed terms against the fresh authenticated profile before SMS.
        if data not in catalog(session.profile):
            journal.transition(offer_id, owner, state, "terms_changed")
        elif journal.transition(offer_id, owner, state, "sms_unknown"):
            # A fresh conversation or offer must not bypass an uncertain earlier SMS.
            if not journal.claim_service_guard(guard_id, guard_owner, offer_id, owner):
                return public_state(journal.get(offer_id, owner))
            audit.info("mode=stand event=service_check_attempt offer_id=%s", offer_id)
            try:
                status, result = await post(session, "/services/check", {"service_id": data["service_id"], "action": data["action"]})
                query = result.get("query_id") if isinstance(result, dict) else None
                if status == 200 and (isinstance(query, str) and query.strip() or type(query) is int and query > 0):
                    data = {**data, "query_id": query}
                    journal.transition(offer_id, owner, "sms_unknown", "code_required", data)
                elif service_error_code(status, result) in SERVICE_REJECTED:
                    journal.transition(offer_id, owner, "sms_unknown", "rejected")
                    journal.transition(guard_id, guard_owner, "unknown", "done")
            except (httpx.HTTPError, ValueError, stand.StandUnavailable):
                pass
    elif code is not None and state in ("code_required", "invalid_code"):
        if journal.transition(offer_id, owner, state, "confirmation_unknown"):
            audit.info("mode=stand event=service_confirm_attempt offer_id=%s", offer_id)
            try:
                status, result = await post(session, "/services/confirm", {"query_id": data["query_id"], "verify_code": code})
                # Only a positive acknowledgement may become 'succeeded'. Unknown schemas stay unknown.
                error_code = service_error_code(status, result)
                if status == 200 and isinstance(result, dict) and result.get("ok") is True:
                    journal.transition(offer_id, owner, "confirmation_unknown", "succeeded")
                    journal.transition(guard_id, guard_owner, "unknown", "done")
                elif error_code == 10213:
                    journal.transition(offer_id, owner, "confirmation_unknown", "invalid_code")
                elif error_code in CODE_CLOSED or error_code in SERVICE_REJECTED:
                    state = "expired" if error_code in CODE_CLOSED else "rejected"
                    journal.transition(offer_id, owner, "confirmation_unknown", state)
                    journal.transition(guard_id, guard_owner, "unknown", "done")
            except (httpx.HTTPError, ValueError, stand.StandUnavailable):
                pass
    result = public_state(journal.get(offer_id, owner))
    audit.info("mode=stand event=service_result offer_id=%s status=%s", offer_id, result["status"])
    return result


def public_state(row):
    return {"offer_id": row["id"], "status": row["state"]}


def handoff_key(owner, payload):
    identity = payload if payload["intent"] == "dispute_charge" else {**payload, "summary": "Нужна помощь оператора."}
    return hashlib.sha256((owner + json.dumps(identity, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()


async def deliver(session, payload, *, offer_id, legacy_key=None):
    # Keep the pre-upgrade key even when the question sent to the stand is shortened.
    owner = "stand:" + session.subscriber
    key = handoff_key(owner, payload)
    journal = store()
    if legacy_key and (journal.get(legacy_key, owner) or not journal.get(key, owner)):
        key = legacy_key
    journal.create(owner, "handoff", {}, key=key)
    if journal.transition(key, owner, "offered", "unknown"):
        audit.info("mode=stand event=handoff_attempt offer_id=%s", offer_id)
        try:
            status, result = await post(session, "/handoff", payload)
            receipt = result.get("ticket_id") if isinstance(result, dict) else None
            if type(receipt) is int and receipt > 0:
                receipt = str(receipt)
            if status == 200 and isinstance(receipt, str) and receipt.strip():
                journal.transition(key, owner, "unknown", "accepted", {"id": receipt.strip()[:160]})
            elif status == 200 and isinstance(result, dict) and result.get("status") == "rejected":
                journal.transition(key, owner, "unknown", "rejected")
        except (httpx.HTTPError, ValueError, stand.StandUnavailable):
            pass
    row = journal.get(key, owner)
    audit.info("mode=stand event=handoff_result offer_id=%s status=%s", offer_id, row["state"])
    from .contracts import HandoffState
    return HandoffState(status=row["state"], id=row["data"].get("id"))
