import { useMutation, useQuery } from '@tanstack/react-query';
import { getCommand, submitCommand } from '../../api/simulation';
import type { ObjectRequest } from './types';

export function useObjectCommand(runId: string, editable: boolean) {
  const send = useMutation({
    mutationFn: (request: ObjectRequest) => submitCommand(runId, request),
    retry: false,
  });
  const command = send.data;
  const poll = useQuery({
    queryKey: ['object-command', runId, command?.command_id],
    queryFn: ({ signal }) => getCommand(runId, command!.command_id, signal),
    enabled: Boolean(editable && command && !['applied', 'rejected'].includes(command.status)),
    refetchInterval: query => ['applied', 'rejected'].includes(query.state.data?.status ?? '') ? false : 700,
    refetchOnWindowFocus: false,
  });
  const result = poll.data ?? command;
  const pending = send.isPending || Boolean(result && !['applied', 'rejected'].includes(result.status));
  const disabled = !editable || pending || send.isError;
  return { send, result, pending, disabled, pollFailed: poll.isError };
}
