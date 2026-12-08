// Turn a thrown error from the Plexio API into a message a user can act on.
// The backend returns { detail, code } and an X-Plexio-Error header; prefer
// its detail, then explain the stable code, then fall back to the Error text.

const CODE_MESSAGES: Record<string, string> = {
  'plex-auth-expired': 'Plex rejected the saved token. Reconnect Plex and retry.',
  'plex-timeout': 'The Plex server timed out. Check it is running and reachable.',
  'plex-unreachable': 'Could not reach the Plex server. Check its URL and network.',
  'plex-bad-response': 'The Plex server returned an invalid response.',
};

const GENERIC_MESSAGE = 'Could not complete the request. Please retry.';

interface ApiErrorShape {
  response?: {
    status?: number;
    data?: { detail?: unknown; code?: unknown };
  };
}

// A Plex 401 means the stored token is no longer valid: the user must
// reconnect instead of retrying with the same credentials.
export function isAuthExpired(error: unknown): boolean {
  return (error as ApiErrorShape | undefined)?.response?.status === 401;
}

export function describeError(error: unknown): string {
  const data = (error as ApiErrorShape | undefined)?.response?.data;
  if (data && typeof data.detail === 'string' && data.detail) {
    return data.detail;
  }
  if (data && typeof data.code === 'string') {
    if (CODE_MESSAGES[data.code]) {
      return CODE_MESSAGES[data.code];
    }
    if (data.code.startsWith('plex-upstream-')) {
      const status = data.code.slice('plex-upstream-'.length);
      return `The Plex server returned HTTP ${status}.`;
    }
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return GENERIC_MESSAGE;
}
