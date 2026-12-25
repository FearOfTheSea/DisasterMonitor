import { jsonRequest } from '@/shared/api/http';
import {
  validatedAssistantResponse,
  validatedConversation,
  validatedConversationSummaries,
} from '@/features/assistant/api/assistantResponseValidation';
import type {
  AssistantReport,
  AssistantRequest,
  AssistantResponse,
  ConversationSummary,
  MapView,
  PersistedConversation,
} from '@/shared/types/assistant';

export class AssistantApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = 'AssistantApiError';
  }
}

export class AssistantClient {
  constructor(private readonly baseUrl: string) {}

  async ask(
    question: string,
    conversationId: string | null,
    mapView: MapView,
    signal?: AbortSignal,
  ): Promise<AssistantResponse> {
    const payload: AssistantRequest = {
      question,
      ...(conversationId ? { conversation_id: conversationId } : {}),
      map_view: {
        center_latitude: mapView.centerLatitude,
        center_longitude: mapView.centerLongitude,
        zoom: mapView.zoom,
      },
    };

    let response: Response;
    try {
      response = await fetch(
        `${this.baseUrl}/assistant`,
        jsonRequest(payload, signal ? { signal } : undefined),
      );
    } catch {
      throw unreachableApiError();
    }

    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      throw responseError(body, response.status, 'The assistant request failed.');
    }
    const validated = validatedAssistantResponse(body);
    if (
      !validated ||
      !validated.conversation_id.trim() ||
      (conversationId !== null && validated.conversation_id !== conversationId)
    ) {
      throw new AssistantApiError(
        'The API returned an invalid assistant response.',
        502,
      );
    }
    return validated;
  }

  async listConversations(signal?: AbortSignal): Promise<ConversationSummary[]> {
    const body = await this.request(
      '/conversations',
      'GET',
      'conversation list',
      signal,
    );
    const validated = validatedConversationSummaries(body);
    if (!validated) {
      throw new AssistantApiError(
        'The API returned an invalid conversation list.',
        502,
      );
    }
    return validated;
  }

  async getConversation(
    conversationId: string,
    signal?: AbortSignal,
  ): Promise<PersistedConversation> {
    const body = await this.request(
      `/conversations/${encodeURIComponent(conversationId)}`,
      'GET',
      'conversation',
      signal,
    );
    const validated = validatedConversation(body);
    if (
      !validated ||
      validated.conversation_id !== conversationId ||
      validated.messages.some(
        ({ assistant_response }) =>
          assistant_response && assistant_response.conversation_id !== conversationId,
      )
    ) {
      throw new AssistantApiError('The API returned an invalid conversation.', 502);
    }
    return validated;
  }

  async deleteConversation(conversationId: string): Promise<void> {
    await this.request(
      `/conversations/${encodeURIComponent(conversationId)}`,
      'DELETE',
      'conversation deletion',
    );
  }

  private async request(
    path: string,
    method: 'GET' | 'DELETE',
    resource: string,
    signal?: AbortSignal,
  ): Promise<unknown> {
    let response: Response;
    try {
      response = await fetch(`${this.baseUrl}${path}`, {
        method,
        headers: method === 'GET' ? undefined : { 'Content-Type': 'application/json' },
        signal,
      });
    } catch (error) {
      if (signal?.aborted) throw error;
      throw unreachableApiError();
    }

    if (response.status === 204) return undefined;
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      throw responseError(body, response.status, `The ${resource} request failed.`);
    }
    return body;
  }
}

function unreachableApiError(): AssistantApiError {
  return new AssistantApiError(
    'The API could not be reached. Check your connection and try again.',
    0,
  );
}

function responseError(
  body: unknown,
  status: number,
  fallback: string,
): AssistantApiError {
  const detail =
    body && typeof body === 'object' && 'detail' in body ? body.detail : null;
  if (status === 422 && Array.isArray(detail)) {
    const question = detail.find(
      (issue) =>
        Array.isArray(issue?.loc) &&
        issue.loc[0] === 'body' &&
        issue.loc[1] === 'question',
    );
    if (
      question?.type === 'string_too_long' &&
      Number.isSafeInteger(question.ctx?.max_length)
    ) {
      const limit = question.ctx.max_length.toLocaleString('en-US');
      return new AssistantApiError(
        `Question must be ${limit} characters or fewer.`,
        status,
      );
    }
    return new AssistantApiError(
      'Check your question and map selection, then try again.',
      status,
    );
  }
  return new AssistantApiError(
    typeof detail === 'string' && detail.trim() ? detail : fallback,
    status,
  );
}

export function toAssistantReport(
  response: AssistantResponse,
): AssistantReport | undefined {
  if (
    !response.response_type?.startsWith('current_disaster') ||
    (!response.investigation_case &&
      !response.selected_event &&
      !(response.sections?.length || 0))
  ) {
    return undefined;
  }
  return {
    responseType: response.response_type,
    originalMessage: response.original_message ?? undefined,
    responseLanguage: response.response_language ?? undefined,
    selectedEvent: response.selected_event ?? undefined,
    retrievalTime: response.retrieval_time ?? undefined,
    sources: response.sources ?? [],
    warnings: response.warnings ?? [],
    sections: response.sections ?? [],
    partial: response.partial ?? false,
    investigation: response.investigation ?? undefined,
    investigationCase: response.investigation_case ?? undefined,
    decisionSupport: response.decision_support ?? undefined,
    multimodal: response.multimodal ?? undefined,
    commonOperationalPicture: response.common_operational_picture ?? undefined,
    mediaGallery: response.media_gallery ?? undefined,
    claims: response.claims ?? [],
    timeline: response.timeline ?? [],
  };
}
