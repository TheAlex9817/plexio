import { describe, expect, it, vi } from 'vitest';
import { formatConnectionAddress } from '@/components/configurationForm/utils.tsx';
import { formSchema } from '@/components/configurationForm/formSchema.tsx';
import { describeError, isAuthExpired } from '@/lib/errors.ts';
import { reducer } from '@/hooks/useToast.ts';

describe('isAuthExpired', () => {
  it('is true only for a 401 response', () => {
    expect(isAuthExpired({ isAxiosError: true, response: { status: 401 } })).toBe(
      true,
    );
    expect(isAuthExpired({ response: { status: 500 } })).toBe(false);
    expect(isAuthExpired(new Error('net'))).toBe(false);
    expect(isAuthExpired(undefined)).toBe(false);
  });
});

describe('describeError', () => {
  it('prefers the backend detail message', () => {
    expect(
      describeError({
        response: { data: { detail: 'Plex rejected the credentials' } },
      }),
    ).toBe('Plex rejected the credentials');
  });

  it('explains known error codes when there is no detail', () => {
    expect(
      describeError({ response: { data: { code: 'plex-auth-expired' } } }),
    ).toMatch(/reconnect/i);
    expect(
      describeError({ response: { data: { code: 'plex-timeout' } } }),
    ).toMatch(/timed out/i);
    expect(
      describeError({ response: { data: { code: 'plex-unreachable' } } }),
    ).toMatch(/reach/i);
  });

  it('falls back to the Error message, then a generic message', () => {
    expect(describeError(new Error('boom'))).toBe('boom');
    expect(describeError(undefined)).toMatch(/could not/i);
  });
});

describe('formatConnectionAddress', () => {
  it('keeps host and port for a plain URL', () => {
    expect(formatConnectionAddress('https://plex.example.test:32400')).toBe(
      'plex.example.test:32400',
    );
  });

  it('decodes the IPv4 embedded in a plex.direct hostname', () => {
    expect(
      formatConnectionAddress('https://192-168-1-2.abc.plex.direct:32400'),
    ).toBe('192.168.1.2:32400');
  });

  it('keeps bracketed IPv6 hosts and drops the default port', () => {
    expect(formatConnectionAddress('http://[2001:db8::1]:32400')).toBe(
      '[2001:db8::1]:32400',
    );
    expect(formatConnectionAddress('https://plex.example.test')).toBe(
      'plex.example.test',
    );
  });
});

describe('formSchema', () => {
  const valid = {
    serverName: 'Home',
    discoveryUrl: 'https://plex.example.test:32400',
    streamingUrl: 'https://plex.example.test:32400',
    sections: [{ key: '1', title: 'Movies', type: 'movie' as const }],
    includeCollections: false,
    collections: [],
    includeDirectPlay: true,
    includeConnectionFallbacks: false,
    includeTranscodeOriginal: false,
    includeTranscodeDown: false,
    includePlexTv: false,
    reportPlayback: false,
    proxyStreams: true,
  };

  it('accepts a valid configuration', () => {
    expect(formSchema.safeParse(valid).success).toBe(true);
  });

  it('rejects a non-URL discovery address', () => {
    expect(
      formSchema.safeParse({ ...valid, discoveryUrl: 'not a url' }).success,
    ).toBe(false);
  });

  it('rejects an unknown section type', () => {
    expect(
      formSchema.safeParse({
        ...valid,
        sections: [{ key: '1', title: 'Movies', type: 'episode' }],
      }).success,
    ).toBe(false);
  });

  it('rejects a non-numeric collection rating key', () => {
    expect(
      formSchema.safeParse({
        ...valid,
        collections: [
          { ratingKey: 'x', sectionKey: '1', title: 'C', type: 'movie' },
        ],
      }).success,
    ).toBe(false);
  });
});

describe('useToast reducer', () => {
  const toast = (id: string) => ({ id, open: true, title: id });

  it('prepends new toasts and caps the list', () => {
    let state: ReturnType<typeof reducer> = { toasts: [] };
    for (let i = 0; i < 7; i += 1) {
      state = reducer(state, { type: 'ADD_TOAST', toast: toast(`t${i}`) });
    }
    expect(state.toasts).toHaveLength(5);
    expect(state.toasts[0].id).toBe('t6');
  });

  it('updates a toast by id', () => {
    const state = reducer(
      { toasts: [toast('a')] },
      { type: 'UPDATE_TOAST', toast: { id: 'a', title: 'updated' } },
    );
    expect(state.toasts[0].title).toBe('updated');
  });

  it('marks a toast closed on dismiss', () => {
    const state = reducer(
      { toasts: [toast('a')] },
      { type: 'DISMISS_TOAST', toastId: 'a' },
    );
    expect(state.toasts[0].open).toBe(false);
  });

  it('removes one toast or all of them', () => {
    const one = reducer(
      { toasts: [toast('a'), toast('b')] },
      { type: 'REMOVE_TOAST', toastId: 'a' },
    );
    expect(one.toasts.map((t) => t.id)).toEqual(['b']);
    const all = reducer(one, { type: 'REMOVE_TOAST' });
    expect(all.toasts).toEqual([]);
  });
});

describe('getPlexUser', () => {
  it('rethrows a 401 so a stale token can be cleared', async () => {
    const axios = await import('axios');
    const get = vi
      .spyOn(axios.default, 'get')
      .mockRejectedValue({ isAxiosError: true, response: { status: 401 } });
    const { getPlexUser } = await import('@/services/PlexService.tsx');

    await expect(getPlexUser('token', 'client')).rejects.toBeDefined();
    get.mockRestore();
  });

  it('returns null on other errors', async () => {
    const axios = await import('axios');
    const get = vi
      .spyOn(axios.default, 'get')
      .mockRejectedValue(new Error('network'));
    const { getPlexUser } = await import('@/services/PlexService.tsx');

    await expect(getPlexUser('token', 'client')).resolves.toBeNull();
    get.mockRestore();
  });
});

describe('getPlexServers', () => {
  it('keeps servers with a server role and token, tolerating missing provides', async () => {
    const axios = await import('axios');
    const get = vi.spyOn(axios.default, 'get').mockResolvedValue({
      data: [
        { name: 'ok', provides: 'server', accessToken: 't' },
        { name: 'no-provides', accessToken: 't' },
        { name: 'only-client', provides: 'client', accessToken: 't' },
        { name: 'no-token', provides: 'server' },
      ],
    });
    const { getPlexServers } = await import('@/services/PlexService.tsx');

    // A missing `provides` used to throw; it is now excluded without crashing.
    const servers = await getPlexServers('token', 'client');

    expect(servers.map((s) => s.name)).toEqual(['ok']);
    get.mockRestore();
  });
});
