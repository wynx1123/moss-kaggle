import React from 'react';
import { ChevronDown } from 'lucide-react';

export default function ChannelSection({ id, icon: Icon, title, summary, open, children }) {
  return (
    <details id={id} className="ms-channel-section" open={open}>
      <summary>
        <Icon size={17} aria-hidden="true" />
        <span>{title}</span>
        <span className="ms-channel-summary">{summary}</span>
        <ChevronDown size={16} className="ms-channel-chevron" aria-hidden="true" />
      </summary>
      <div className="ms-channel-body">{children}</div>
    </details>
  );
}
