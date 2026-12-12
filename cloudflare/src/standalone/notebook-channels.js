import channels from '../../../notebooks/channels.json' with { type: 'json' };
import { StudioError } from './studio-store.js';

export const NOTEBOOK_PROVIDERS = [...new Set(channels.map(channel => channel.provider))];
export const isDirectProvider = provider => provider === 'external' || NOTEBOOK_PROVIDERS.includes(provider);
export function notebookChannel(provider, instanceType = 'gpu') {
  const channel = channels.find(item => item.provider === provider && item.instance_type === instanceType);
  if (!channel) throw new StudioError('Notebook 渠道或实例类型无效');
  return channel;
}
