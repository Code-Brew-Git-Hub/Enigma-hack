const branch3 = Object.freeze({
  allowlist_restriction_active: false,
  service_codes: Object.freeze([1244]),
  service_list_complete: true,
  remaining_internet_bytes: 0,
  billing_status: 3,
  subscription_fee_kopecks: 35000,
  balance_kopecks: 30000,
});

export const internetSnapshots = Object.freeze({
  branch3,
  unknownBillingStatus: Object.freeze({ ...branch3, billing_status: null }),
});

// Fixed outcomes from the published diagnosis types for the demo server.
export function internetFixtureResult(snapshot) {
  const checked_facts = [
    { field: 'remaining_internet_bytes', value: snapshot.remaining_internet_bytes },
    { field: 'subscription_fee_kopecks', value: snapshot.subscription_fee_kopecks },
    { field: 'balance_kopecks', value: snapshot.balance_kopecks },
  ];

  if (snapshot.billing_status === null) {
    return {
      decision: 'clarify',
      diagnosis: {
        reason: null,
        checked_facts,
        top_up_kopecks: null,
        next_step: null,
        missing_fact: 'billing_status',
      },
    };
  }

  return {
    decision: 'self',
    diagnosis: {
      reason: 3,
      checked_facts,
      top_up_kopecks: 5001,
      next_step: 'top_up_then_toggle_airplane_mode',
      missing_fact: null,
    },
  };
}
