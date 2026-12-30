import { useQuery } from '@tanstack/react-query';
import { createContext, useContext } from 'react';
import { fetchAccessMode, resolveAccessPermissions } from '../../api/access-mode';

export const RestrictedRun = createContext(false);

export function useAccessMode() {
  const query = useQuery({
    queryKey: ['access-mode'],
    queryFn: ({ signal }) => fetchAccessMode(signal),
    staleTime: Number.POSITIVE_INFINITY,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: 1,
  });

  const mode = query.data ?? { readOnly: true };
  const teacher = mode.role === 'teacher' ? mode.policy : undefined;
  const restricted = useContext(RestrictedRun);
  return {
    ...mode,
    readOnly: mode.readOnly || restricted,
    ...resolveAccessPermissions(mode.readOnly || restricted, teacher),
    teacher,
    loaded: query.isFetched,
  };
}
