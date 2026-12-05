import { describe } from './api';

type Json = Record<string, unknown>;

interface JsonParsers {
  parseCreationOptionsFromJSON?: (json: unknown) => PublicKeyCredentialCreationOptions;
  parseRequestOptionsFromJSON?: (json: unknown) => PublicKeyCredentialRequestOptions;
}

function fromBase64Url(text: string): ArrayBuffer {
  const base64 = text.replace(/-/g, '+').replace(/_/g, '/');
  const binary = atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, '='));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes.buffer;
}

function toBase64Url(buffer: ArrayBuffer): string {
  let binary = '';
  for (const byte of new Uint8Array(buffer)) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function decodeIds(list: unknown): Json[] | undefined {
  if (!Array.isArray(list)) return undefined;
  return list.map((entry: Json) => ({ ...entry, id: fromBase64Url(String(entry.id)) }));
}

// Browsers without the JSON helpers get the same result from decoding the
// base64url fields by hand.
function creationOptions(json: unknown): PublicKeyCredentialCreationOptions {
  const parsers = PublicKeyCredential as unknown as JsonParsers;
  if (parsers.parseCreationOptionsFromJSON) return parsers.parseCreationOptionsFromJSON(json);
  const options = json as Json;
  const user = options.user as Json;
  return {
    ...options,
    challenge: fromBase64Url(String(options.challenge)),
    user: { ...user, id: fromBase64Url(String(user.id)) },
    excludeCredentials: decodeIds(options.excludeCredentials),
  } as unknown as PublicKeyCredentialCreationOptions;
}

function requestOptions(json: unknown): PublicKeyCredentialRequestOptions {
  const parsers = PublicKeyCredential as unknown as JsonParsers;
  if (parsers.parseRequestOptionsFromJSON) return parsers.parseRequestOptionsFromJSON(json);
  const options = json as Json;
  return {
    ...options,
    challenge: fromBase64Url(String(options.challenge)),
    allowCredentials: decodeIds(options.allowCredentials),
  } as unknown as PublicKeyCredentialRequestOptions;
}

function toJson(credential: PublicKeyCredential): unknown {
  const native = credential as PublicKeyCredential & { toJSON?: () => unknown };
  if (typeof native.toJSON === 'function') return native.toJSON();

  const r = credential.response as AuthenticatorResponse &
    Partial<AuthenticatorAttestationResponse> &
    Partial<AuthenticatorAssertionResponse>;
  const response: Json = { clientDataJSON: toBase64Url(r.clientDataJSON) };
  if (r.attestationObject) {
    response.attestationObject = toBase64Url(r.attestationObject);
    response.transports = r.getTransports?.() ?? [];
  }
  if (r.authenticatorData) response.authenticatorData = toBase64Url(r.authenticatorData);
  if (r.signature) response.signature = toBase64Url(r.signature);
  if (r.userHandle) response.userHandle = toBase64Url(r.userHandle);
  return {
    id: credential.id,
    rawId: toBase64Url(credential.rawId),
    type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment,
    clientExtensionResults: credential.getClientExtensionResults(),
    response,
  };
}

export function passkeysSupported(): boolean {
  return typeof window.PublicKeyCredential === 'function' && 'credentials' in navigator;
}

export async function createPasskey(optionsJson: unknown): Promise<unknown> {
  const credential = await navigator.credentials.create({
    publicKey: creationOptions(optionsJson),
  });
  if (!(credential instanceof PublicKeyCredential)) {
    throw new Error('The browser returned no passkey.');
  }
  return toJson(credential);
}

export async function getPasskey(optionsJson: unknown): Promise<unknown> {
  const credential = await navigator.credentials.get({ publicKey: requestOptions(optionsJson) });
  if (!(credential instanceof PublicKeyCredential)) {
    throw new Error('The browser returned no passkey.');
  }
  return toJson(credential);
}

export function passkeyProblem(e: unknown): string {
  if (e instanceof DOMException) {
    if (e.name === 'NotAllowedError') return 'The passkey prompt was dismissed or timed out.';
    if (e.name === 'InvalidStateError') return 'This device already holds a passkey for the dashboard.';
    if (e.name === 'SecurityError') return 'Passkeys are not allowed on this address.';
  }
  return describe(e);
}
