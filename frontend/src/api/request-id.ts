/** Request IDs are correlation keys, including when a teaching host uses HTTP. */
export function newRequestId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const entropy = globalThis.crypto?.getRandomValues(new Uint32Array(4));
  return `request-${Date.now().toString(36)}-${entropy
    ? Array.from(entropy, (part) => part.toString(16).padStart(8, '0')).join('')
    : `${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}`}`;
}
