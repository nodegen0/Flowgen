import { useState, useRef, useEffect } from 'react';
import { isGitUrl, sendChatMessage } from '../api.js';

const QUICK_PROMPTS = [
  'What languages are supported?',
  'How do I read the graphs?',
  'Explain this project',
];

export default function ChatBar({
  onGitUrl,
  projectContext = null,
  placeholder = 'Paste a git URL to analyze, or ask FlowGen AI…',
  compact = false,
}) {
  const [value, setValue] = useState('');
  const [messages, setMessages] = useState([]);
  const [isOpen, setIsOpen] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const messagesEndRef = useRef(null);

  useEffect(() => {
    if (isOpen && messagesEndRef.current) {
      messagesEndRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [messages, isOpen, isLoading]);

  async function submitMessage(rawText) {
    const trimmed = (rawText ?? value).trim();
    if (!trimmed) return;

    if (isGitUrl(trimmed) && onGitUrl) {
      onGitUrl(trimmed);
      setValue('');
      return;
    }

    setValue('');
    setIsOpen(true);
    setMessages((prev) => [...prev, { role: 'user', text: trimmed }]);
    setIsLoading(true);

    try {
      const data = await sendChatMessage(trimmed, projectContext);
      setMessages((prev) => [
        ...prev,
        { role: 'assistant', text: data.response || 'No response received.' },
      ]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          text: `Could not reach FlowGen assistant: ${err.message}`,
          isError: true,
        },
      ]);
    } finally {
      setIsLoading(false);
    }
  }

  function handleKeyDown(e) {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    submitMessage();
  }

  return (
    <div className={`chat-bar-wrap${compact ? ' compact' : ''}`}>
      {isOpen && (
        <div className="chat-drawer" role="region" aria-label="FlowGen AI Assistant">
          <div className="chat-drawer-header">
            <div className="chat-drawer-title">
              <span>FlowGen AI Assistant</span>
              {projectContext?.project_name && (
                <span className="chat-context-badge">{projectContext.project_name}</span>
              )}
            </div>
            <div className="chat-drawer-actions">
              {messages.length > 0 && (
                <button
                  type="button"
                  className="chat-drawer-btn"
                  onClick={() => setMessages([])}
                  title="Clear conversation"
                >
                  Clear
                </button>
              )}
              <button
                type="button"
                className="chat-drawer-btn"
                onClick={() => setIsOpen(false)}
                title="Minimize assistant"
                aria-label="Close chat drawer"
              >
                ✕
              </button>
            </div>
          </div>

          <div className="chat-drawer-messages">
            {messages.length === 0 ? (
              <div className="chat-drawer-empty">
                <p>Ask anything about FlowGen or your analyzed codebase.</p>
                <div className="chat-quick-prompts">
                  {QUICK_PROMPTS.filter((p) => projectContext || p !== 'Explain this project').map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      className="chat-quick-chip"
                      onClick={() => submitMessage(prompt)}
                    >
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              messages.map((m, idx) => (
                <div
                  key={idx}
                  className={`chat-msg ${m.role}${m.isError ? ' error' : ''}`}
                >
                  <div className="chat-msg-bubble">{m.text}</div>
                </div>
              ))
            )}
            {isLoading && (
              <div className="chat-msg assistant">
                <div className="chat-msg-bubble">
                  <div className="ai-dot-pulse">
                    <span /><span /><span />
                  </div>
                </div>
              </div>
            )}
            <div ref={messagesEndRef} />
          </div>
        </div>
      )}

      <div className="chat-bar">
        {/* Gemini-style star icon */}
        <svg
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          style={{ cursor: 'pointer', flexShrink: 0 }}
          onClick={() => setIsOpen((prev) => !prev)}
          title="Toggle AI Assistant"
        >
          <path
            d="M12 2 L13.8 9.5 L21 12 L13.8 14.5 L12 22 L10.2 14.5 L3 12 L10.2 9.5 Z"
            fill="#5b9bff"
            opacity="0.9"
          />
        </svg>
        <input
          type="text"
          placeholder={placeholder}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={handleKeyDown}
        />
        {value && (
          <button
            type="button"
            className="chat-send-btn"
            onClick={() => submitMessage()}
            title="Send"
          >
            ↵
          </button>
        )}
        {value && (
          <svg
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="rgba(255,255,255,0.4)"
            strokeWidth="2"
            style={{ cursor: 'pointer', flexShrink: 0 }}
            onClick={() => setValue('')}
          >
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        )}
      </div>
    </div>
  );
}
