'use client';

import {
  type Dispatch,
  type SetStateAction,
  FormEvent,
  useEffect,
  useRef,
  useState,
} from 'react';

import { OperatorActionCard } from '@/features/assistant/ui/OperatorActionCard';
import { DisasterReportView } from '@/features/assistant/ui/AssistantEvidenceViews';
import type {
  ConversationMessage,
  ConversationSummary,
  ConversationStatus,
} from '@/shared/types/assistant';
import { PanelCloseButton } from '@/shared/ui/PanelCloseButton';

type AssistantPanelProps = {
  conversationId?: string | null;
  conversations?: ConversationSummary[];
  messages: ConversationMessage[];
  status: ConversationStatus;
  conversationLoading?: boolean;
  error: string | null;
  onSubmit: (question: string) => Promise<void | boolean>;
  onClear: () => void;
  onStop?: () => void;
  stopped?: boolean;
  onNewConversation?: () => void;
  onSelectConversation?: (conversationId: string | null) => void | Promise<void>;
  onDeleteConversation?: (conversationId: string) => void | Promise<void>;
  onWatchReady?: () => void;
  onClose?: () => void;
  draft?: string;
  onDraftChange?: Dispatch<SetStateAction<string>>;
  selectedEventContext?: string;
  onReturnToEvent?: () => void;
  focusToken?: number;
};

function ResponseProgress() {
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  useEffect(() => {
    const startedAt = Date.now();
    const timer = window.setInterval(
      () => setElapsedSeconds(Math.floor((Date.now() - startedAt) / 1000)),
      1000,
    );
    return () => window.clearInterval(timer);
  }, []);

  return (
    <>
      Preparing answer… <span aria-hidden="true">{elapsedSeconds}s elapsed</span>
    </>
  );
}

export function AssistantPanel({
  conversationId = null,
  conversations = [],
  messages,
  status,
  conversationLoading = false,
  error,
  onSubmit,
  onClear,
  onStop,
  stopped,
  onNewConversation,
  onSelectConversation,
  onDeleteConversation,
  onWatchReady,
  onClose,
  draft,
  onDraftChange,
  selectedEventContext,
  onReturnToEvent,
  focusToken,
}: AssistantPanelProps) {
  const [localQuestion, setLocalQuestion] = useState('');
  const question = draft ?? localQuestion;
  const setQuestion = onDraftChange ?? setLocalQuestion;
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const previousConversationId = useRef(conversationId);
  const isLoading = status === 'loading';
  const canSubmit = !isLoading && !conversationLoading && Boolean(question.trim());

  useEffect(() => {
    if (focusToken !== undefined) composerRef.current?.focus();
  }, [focusToken]);

  useEffect(() => {
    if (previousConversationId.current && conversationId === null) {
      composerRef.current?.scrollIntoView?.({ block: 'nearest' });
      composerRef.current?.focus();
    }
    previousConversationId.current = conversationId;
  }, [conversationId]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) {
      return;
    }
    const submittedQuestion = question;
    composerRef.current?.focus();
    const completed = await onSubmit(submittedQuestion);
    if (completed !== false) {
      setQuestion((current) => (current === submittedQuestion ? '' : current));
    }
  }

  return (
    <aside
      id="assistant-panel"
      className="assistant-panel"
      aria-label="Disaster Monitor assistant"
      onKeyDown={(event) => {
        if (
          event.key === 'Escape' &&
          !event.defaultPrevented &&
          !event.nativeEvent.isComposing
        )
          onClose?.();
      }}
    >
      <header className="assistant-panel-header">
        <div className="panel-heading">
          {selectedEventContext ? (
            <div className="assistant-event-context">
              <span>Selected event · {selectedEventContext}</span>
              {onReturnToEvent ? (
                <button type="button" onClick={onReturnToEvent}>
                  Return to event
                </button>
              ) : null}
            </div>
          ) : null}
          <h2>Ask Disaster Monitor</h2>
          <p>Ask about current hazards, places, or the map.</p>
        </div>
        {onClose ? (
          <PanelCloseButton label="Close assistant" onClick={onClose} />
        ) : null}
        <div className="conversation-controls">
          <label htmlFor="assistant-conversation">Conversation</label>
          <select
            id="assistant-conversation"
            value={conversationId ?? ''}
            onChange={(event) => onSelectConversation?.(event.target.value || null)}
            disabled={isLoading}
          >
            <option value="">New conversation</option>
            {conversations.map((conversation) => (
              <option
                key={conversation.conversation_id}
                value={conversation.conversation_id}
              >
                {conversation.preview || 'Untitled conversation'}
              </option>
            ))}
          </select>
          {conversationId && onDeleteConversation && (
            <button
              type="button"
              onClick={() => void onDeleteConversation(conversationId)}
              disabled={isLoading}
            >
              Delete conversation
            </button>
          )}
        </div>
      </header>
      <details className="availability-note">
        <summary>About sources and coverage</summary>
        <p>
          Source-backed current disaster reports are available for recognized requests;
          unsupported coverage is reported explicitly. Selected events can include
          bounded source-photo previews when date, disaster, geography, credit, and
          source policy agree. Operator-supplied imagery remains a separate analytical
          path.
        </p>
      </details>
      <div className="message-list" aria-live="polite">
        {conversationLoading ? <p role="status">Loading conversation…</p> : null}
        {messages.length === 0 && !isLoading && !conversationLoading ? (
          <div className="empty-state">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M19 14.5a4 4 0 0 1-4 4H9l-5 3v-7a4 4 0 0 1-1-2.7V7a4 4 0 0 1 4-4h8a4 4 0 0 1 4 4z" />
            </svg>
            <strong>Start with a question.</strong>
            <p>
              Explore a place, make sense of an event, or find the evidence behind a
              report.
            </p>
            <div className="assistant-starters">
              {[
                ['Understand this map', 'What does this map show?'],
                [
                  'Explore recent earthquakes',
                  'What are the latest earthquakes in Japan?',
                ],
                ['Investigate flooding', 'What is the latest flooding in Vietnam?'],
              ].map(([label, prompt]) => (
                <button
                  key={label}
                  type="button"
                  disabled={isLoading}
                  onClick={() => {
                    setQuestion(prompt);
                    composerRef.current?.focus();
                  }}
                >
                  {label}
                  <svg
                    viewBox="0 0 20 20"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                    aria-hidden="true"
                  >
                    <path d="M5 15 15 5M5 5h10v10" />
                  </svg>
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((message) => (
            <div key={message.id} className={`message message-${message.role}`}>
              <span className="message-label">
                {message.role === 'user' ? 'You' : 'Assistant'}
              </span>
              {message.report ? (
                <DisasterReportView report={message.report} message={message.content} />
              ) : (
                message.content
              )}
              {message.operatorActions?.map((action) =>
                action.action_type === 'create_incident_watch' ? (
                  <OperatorActionCard
                    key={`${message.id}:${action.action_id}`}
                    action={action}
                    onWatchReady={onWatchReady}
                  />
                ) : null,
              )}
            </div>
          ))
        )}
        {isLoading && (
          <div className="message message-assistant message-loading" role="status">
            <span className="loading-indicator" aria-hidden="true" />
            <span className="message-label">Assistant</span>
            <ResponseProgress />
          </div>
        )}
      </div>
      {error && (
        <div className="assistant-error" role="alert">
          {error}
        </div>
      )}
      <form className="assistant-form" onSubmit={handleSubmit}>
        <label htmlFor="assistant-question" className="message-label">
          Question
        </label>
        {stopped && (
          <small role="status">
            Stopped waiting. The answer may still appear in conversation history.
          </small>
        )}
        <textarea
          id="assistant-question"
          ref={composerRef}
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="Ask about the map or disaster monitoring…"
          readOnly={isLoading}
          rows={2}
        />
        <div className="assistant-form-footer">
          <button
            type="button"
            onClick={onNewConversation ?? onClear}
            disabled={isLoading}
          >
            New conversation
          </button>
          <div>
            {isLoading && (
              <span className="loading-label">Local model is responding… </span>
            )}
            {isLoading && onStop ? (
              <button
                key="stop"
                className="assistant-submit"
                type="button"
                onClick={() => {
                  onStop();
                  composerRef.current?.focus();
                }}
              >
                Stop waiting
              </button>
            ) : (
              <button className="assistant-submit" type="submit" disabled={!canSubmit}>
                Ask assistant
              </button>
            )}
          </div>
        </div>
      </form>
    </aside>
  );
}
