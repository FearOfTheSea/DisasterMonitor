'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
  AssistantClient,
  toAssistantReport,
} from '@/features/assistant/api/assistantClient';
import { DEFAULT_MAP_VIEW, API_BASE_URL } from '@/shared/config/runtime';
import type {
  AssistantResponse,
  ConversationMessage,
  ConversationSummary,
  ConversationStatus,
  MapView,
} from '@/shared/types/assistant';

type Transcript = {
  id: string | null;
  messages: ConversationMessage[];
  status: ConversationStatus;
  stopped?: boolean;
};

const EMPTY_TRANSCRIPT: Transcript = { id: null, messages: [], status: 'idle' };

export function useAssistantConversation() {
  const client = useMemo(() => new AssistantClient(API_BASE_URL), []);
  const [transcript, setTranscript] = useState(EMPTY_TRANSCRIPT);
  const { id: conversationId, messages, status } = transcript;
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [conversationLoading, setConversationLoading] = useState(false);
  const pendingSelection = useRef<{
    conversationId: string;
    controller: AbortController;
  } | null>(null);
  const pendingList = useRef<AbortController | null>(null);
  const pendingDeletions = useRef(new Set<string>());
  const submitting = useRef<{ controller: AbortController; messageId: string } | null>(
    null,
  );

  const refreshConversations = useCallback(
    async (reportFailure = false) => {
      pendingList.current?.abort();
      const controller = new AbortController();
      pendingList.current = controller;
      try {
        const loaded = await client.listConversations(controller.signal);
        if (!controller.signal.aborted) setConversations(loaded);
      } catch (caught) {
        if (reportFailure && !controller.signal.aborted) {
          setError(
            caught instanceof Error
              ? caught.message
              : 'The conversations failed to load.',
          );
        }
      } finally {
        if (pendingList.current === controller) pendingList.current = null;
      }
    },
    [client],
  );

  useEffect(() => {
    let active = true;
    queueMicrotask(() => {
      if (active) void refreshConversations(true);
    });
    return () => {
      active = false;
      submitting.current?.controller.abort();
      submitting.current = null;
      pendingList.current?.abort();
      pendingSelection.current?.controller.abort();
      pendingSelection.current = null;
    };
  }, [refreshConversations]);

  const startNewConversation = useCallback(() => {
    if (submitting.current) return;
    pendingSelection.current?.controller.abort();
    pendingSelection.current = null;
    setConversationLoading(false);
    setTranscript(EMPTY_TRANSCRIPT);
    setError(null);
  }, []);

  const selectConversation = useCallback(
    async (selectedId: string | null) => {
      if (submitting.current) return;
      if (!selectedId) {
        startNewConversation();
        return;
      }
      if (pendingDeletions.current.has(selectedId)) return;
      pendingSelection.current?.controller.abort();
      const selection = {
        conversationId: selectedId,
        controller: new AbortController(),
      };
      pendingSelection.current = selection;
      setConversationLoading(true);
      setError(null);
      try {
        const loaded = await client.getConversation(
          selectedId,
          selection.controller.signal,
        );
        if (pendingSelection.current !== selection) return;
        setTranscript({
          id: loaded.conversation_id,
          status: 'idle',
          messages: loaded.messages.map(({ id, role, content, assistant_response }) =>
            assistant_response
              ? assistantMessage(id, assistant_response)
              : { id, role, content },
          ),
        });
      } catch (caught) {
        if (pendingSelection.current !== selection) return;
        setError(
          caught instanceof Error ? caught.message : 'The conversation failed to load.',
        );
      } finally {
        if (pendingSelection.current === selection) {
          pendingSelection.current = null;
          setConversationLoading(false);
        }
      }
    },
    [client, startNewConversation],
  );

  const deleteConversation = useCallback(
    async (selectedId: string) => {
      const deletions = pendingDeletions.current;
      if (submitting.current || deletions.has(selectedId)) return;
      deletions.add(selectedId);
      setError(null);
      try {
        await client.deleteConversation(selectedId);
        setConversations((current) =>
          current.filter((conversation) => conversation.conversation_id !== selectedId),
        );
        if (pendingSelection.current?.conversationId === selectedId) {
          pendingSelection.current.controller.abort();
          pendingSelection.current = null;
          setConversationLoading(false);
        }
        setTranscript((current) =>
          current.id === selectedId ? EMPTY_TRANSCRIPT : current,
        );
        if (pendingList.current) void refreshConversations();
      } catch (caught) {
        setError(
          caught instanceof Error
            ? caught.message
            : 'The conversation failed to delete.',
        );
      } finally {
        deletions.delete(selectedId);
      }
    },
    [client, refreshConversations],
  );

  const stopWaiting = useCallback(() => {
    const turn = submitting.current;
    if (!turn) return;
    submitting.current = null;
    turn.controller.abort();
    setTranscript((current) => ({
      ...current,
      messages: current.messages.filter((message) => message.id !== turn.messageId),
      status: 'idle',
      stopped: true,
    }));
  }, []);

  const submit = useCallback(
    async (
      question: string,
      mapView: MapView = DEFAULT_MAP_VIEW,
    ): Promise<AssistantResponse | undefined> => {
      const normalizedQuestion = question.trim();
      if (
        !normalizedQuestion ||
        submitting.current ||
        pendingSelection.current ||
        (conversationId !== null && pendingDeletions.current.has(conversationId))
      ) {
        return undefined;
      }

      const userMessage: ConversationMessage = {
        id: crypto.randomUUID(),
        role: 'user',
        content: normalizedQuestion,
      };
      const turn = { controller: new AbortController(), messageId: userMessage.id };
      submitting.current = turn;
      setTranscript((current) => ({
        ...current,
        messages: [...current.messages, userMessage],
        status: 'loading',
        stopped: false,
      }));
      setError(null);

      try {
        const response = await client.ask(
          normalizedQuestion,
          conversationId,
          mapView,
          turn.controller.signal,
        );
        if (submitting.current !== turn) return undefined;
        const message = assistantMessage(crypto.randomUUID(), response);
        setTranscript((current) => ({
          ...current,
          id: response.conversation_id,
          messages: [...current.messages, message],
          status: 'idle',
        }));
        void refreshConversations();
        return response;
      } catch (caught) {
        if (submitting.current !== turn) return undefined;
        setTranscript((current) => ({
          ...current,
          messages: current.messages.filter((message) => message.id !== userMessage.id),
          status: 'error',
        }));
        setError(caught instanceof Error ? caught.message : 'The assistant failed.');
        return undefined;
      } finally {
        if (submitting.current === turn) submitting.current = null;
      }
    },
    [client, conversationId, refreshConversations],
  );

  const clear = startNewConversation;

  return {
    conversationId,
    messages,
    conversations,
    status,
    error,
    conversationLoading,
    submit,
    stopWaiting,
    stopped: transcript.stopped,
    clear,
    startNewConversation,
    selectConversation,
    deleteConversation,
  };
}

function assistantMessage(
  id: string,
  response: AssistantResponse,
): ConversationMessage {
  const report = toAssistantReport(response);
  return {
    id,
    role: 'assistant',
    content: response.message,
    ...(response.map_action ? { mapAction: response.map_action } : {}),
    ...(response.operator_actions?.length
      ? { operatorActions: response.operator_actions }
      : {}),
    ...(report ? { report } : {}),
  };
}
