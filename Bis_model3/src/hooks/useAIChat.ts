import { useState, useEffect, useCallback } from 'react';
import { ChatMessageItem } from '../types/ai';
import { aiApi } from '../services/aiApi';
import { handleApiError } from '../services/api';

export const useAIChat = (applicationId?: string) => {
  const [messages, setMessages] = useState<ChatMessageItem[]>([]);
  const [isSending, setIsSending] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [lastFailedMessage, setLastFailedMessage] = useState<string | null>(null);
  const [conversationId, setConversationId] = useState<string>(() => `web-${Date.now()}-${Math.random().toString(36).substring(2, 8)}`);

  useEffect(() => {
    const loadHistory = async () => {
      try {
        const history = await aiApi.getChatHistory(applicationId);
        setMessages(history);
      } catch (err) {
        setError(handleApiError(err));
      }
    };
    loadHistory();
  }, [applicationId]);

  const sendMessage = useCallback(async (content: string) => {
    const trimmed = content.trim();
    if (!trimmed || isSending) return;

    const userMessage: ChatMessageItem = {
      id: `usr-msg-${Date.now()}`,
      role: 'user',
      content: trimmed,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
      conversationId,
    };

    aiApi.recordUserMessage(userMessage);
    setMessages(prev => [...prev, userMessage]);
    setIsSending(true);
    setError(null);
    setLastFailedMessage(null);

    try {
      const response = await aiApi.sendMessage({
        message: trimmed,
        applicationId,
        conversationId,
      });
      if (!response?.content?.trim()) {
        setLastFailedMessage(trimmed);
        setError('The AI assistant returned an empty response. Please try again.');
        return;
      }
      if (response.conversationId) {
        setConversationId(response.conversationId);
      }
      setMessages(prev => [...prev, response]);
    } catch (err) {
      setLastFailedMessage(trimmed);
      setError(handleApiError(err));
    } finally {
      setIsSending(false);
    }
  }, [applicationId, conversationId, isSending]);

  const retryLastMessage = useCallback(async () => {
    if (!lastFailedMessage || isSending) return;
    const msgToRetry = lastFailedMessage;
    setLastFailedMessage(null);
    await sendMessage(msgToRetry);
  }, [lastFailedMessage, isSending, sendMessage]);

  const clearError = useCallback(() => {
    setError(null);
  }, []);

  const clearChat = useCallback(async () => {
    await aiApi.clearHistory(applicationId);
    const newId = `web-${Date.now()}-${Math.random().toString(36).substring(2, 8)}`;
    setConversationId(newId);
    setError(null);
    setLastFailedMessage(null);
    const history = await aiApi.getChatHistory(applicationId);
    setMessages(history);
  }, [applicationId]);

  return {
    messages,
    isSending,
    error,
    canRetry: Boolean(lastFailedMessage),
    sendMessage,
    retryLastMessage,
    clearError,
    clearChat,
  };
};
