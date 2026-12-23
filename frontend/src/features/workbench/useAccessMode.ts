import { useQuery } from '@tanstack/react-query';
import { fetchAccessMode } from '../../api/access-mode';

export function useAccessMode() {
  const query = useQuery({
    queryKey: ['access-mode'],
    queryFn: ({ signal }) => fetchAccessMode(signal),
    staleTime: Number.POSITIVE_INFINITY,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: 1,
  });

  return {
    readOnly: query.data?.readOnly === true,
    loaded: query.isFetched,
  };
}
