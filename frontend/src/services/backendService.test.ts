import axios from 'axios';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getCollections } from '@/services/BackendService.tsx';

const request = {
  serverUrl: 'https://plex.example.test:32400',
  serverName: 'Home',
  serverToken: 'server-token',
  accountToken: 'account-token',
  clientIdentifier: 'client',
};

const section = (key: string, title: string) => ({
  key,
  title,
  type: 'movie' as const,
});

describe('getCollections', () => {
  afterEach(() => vi.restoreAllMocks());

  it('tags each collection with its section and sorts by section then title', async () => {
    const get = vi.spyOn(axios, 'get').mockImplementation(((
      _url: string,
      options: { params: { section_key: string } },
    ) => {
      const bySection: Record<string, { ratingKey: string; title: string }[]> =
        {
          '2': [{ ratingKey: '20', title: 'Zeta' }],
          '1': [
            { ratingKey: '11', title: 'Beta' },
            { ratingKey: '10', title: 'Alpha' },
          ],
        };
      return Promise.resolve({
        data: { collections: bySection[options.params.section_key] ?? [] },
      });
    }) as never);

    const collections = await getCollections(request, [
      section('2', 'Shows'),
      section('1', 'Movies'),
    ]);

    expect(get).toHaveBeenCalledTimes(2);
    expect(
      collections.map((c) => [c.sectionTitle, c.title, c.sectionKey, c.type]),
    ).toEqual([
      ['Movies', 'Alpha', '1', 'movie'],
      ['Movies', 'Beta', '1', 'movie'],
      ['Shows', 'Zeta', '2', 'movie'],
    ]);
  });

  it('tolerates a section response without collections', async () => {
    vi.spyOn(axios, 'get').mockResolvedValue({ data: {} });
    const collections = await getCollections(request, [section('1', 'Movies')]);
    expect(collections).toEqual([]);
  });
});
