import { useEffect, useState } from 'react';
import useClientIdentifier from '@/hooks/useClientIdentifier.tsx';
import { PlexToken } from '@/hooks/usePlexToken.tsx';
import { isAuthExpired } from '@/lib/errors.ts';
import { getPlexUser } from '@/services/PlexService.tsx';
import { PlexUser } from '@/types/plex.tsx';

const usePlexUser = (plexToken: PlexToken, onExpired?: () => void) => {
  const [user, setUser] = useState<undefined | null | PlexUser>();
  const clientIdentifier = useClientIdentifier();

  useEffect(() => {
    if (!clientIdentifier) return;
    if (!plexToken) {
      setUser(null);
      return;
    }

    const fetchPlexUser = async (): Promise<void> => {
      try {
        const userData = await getPlexUser(plexToken, clientIdentifier);
        setUser(userData);
      } catch (error) {
        // Stale token: drop it so the login screen appears instead of an
        // endless loading state. Other errors keep the token for a retry.
        if (isAuthExpired(error)) {
          onExpired?.();
        }
        setUser(null);
      }
    };

    void fetchPlexUser();
  }, [clientIdentifier, plexToken, onExpired]);

  return user;
};

export default usePlexUser;
