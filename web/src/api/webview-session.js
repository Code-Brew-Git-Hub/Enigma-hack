// Consume the URL token once; retain it only in React memory, not browser storage.
export function consumeWebViewToken(location, history) {
  const url = new URL(location.href);
  const fragment = new URLSearchParams(url.hash.slice(1));
  const token = fragment.get('token') || url.searchParams.get('token');
  url.searchParams.delete('token');
  fragment.delete('token');
  url.hash = fragment.toString() ? '#' + fragment.toString() : '';
  if (token) history.replaceState(null, '', url.pathname + url.search + url.hash);
  return token || null;
}
