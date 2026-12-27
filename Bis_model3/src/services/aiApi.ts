
import { apiClient, handleApiError } from './api';
import { AIChatRequest, ChatMessageItem } from '../types/ai';

export const createWelcomeMessage = (applicationId?: string): ChatMessageItem => ({
  id: 'msg-welcome',
  role: 'assistant',
  content: applicationId
    ? `👋 **Hello! I am your ISense AI Assistant.**\n\nI am connected to your application dossier for **${applicationId}**. Ask me about required documents, testing parameters, applicable Indian Standards, or certification procedures.`
    : `👋 **Welcome to ISense — Your BIS Regulatory Assistant!**\n\nI provide compliance guidance for Bureau of Indian Standards (BIS) certifications, Indian Standards, laboratory testing protocols, and portal filings.\n\n💡 **How to ask me:**\n• Product Inquiries: e.g., "What standard applies to LED lamps?"\n• Testing Requirements: e.g., "Explain testing clauses for IS 16102"\n• Application Documents: e.g., "Documents required for ISI Mark certification"\n\nWhat product or Indian Standard would you like to explore?`,
  timestamp: new Date().toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
  }),
  sources: [],
});

let activeChatHistory: ChatMessageItem[] = [createWelcomeMessage()];

export const aiApi = {
  getChatHistory: async (
    applicationId?: string
  ): Promise<ChatMessageItem[]> => {
    if (activeChatHistory.length === 0) {
      activeChatHistory = [createWelcomeMessage(applicationId)];
    }

    return [...activeChatHistory];
  },

  recordUserMessage: (msg: ChatMessageItem): void => {
    activeChatHistory.push(msg);
  },

  sendMessage: async (
    payload: AIChatRequest
  ): Promise<ChatMessageItem> => {
    try {
      const response = await apiClient.post<ChatMessageItem>(
        '/api/ai/chat',
        payload
      );

      activeChatHistory.push(response.data);
      return response.data;
    } catch (err) {
      throw new Error(handleApiError(err));
    }
  },

  clearHistory: async (applicationId?: string): Promise<void> => {
    activeChatHistory = [createWelcomeMessage(applicationId)];
  },
};

