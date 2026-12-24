import React from 'react';
import { BookOpen, Brush, ChevronDown, FileText, ImagePlus, Layers, LayoutGrid, Palette, Sparkles } from 'lucide-react';
import { applyArtistPrompt } from '../../promptTools.js';

const modes = [
  { id: 'txt2img', label: '文生图', icon: Sparkles, denoise: 1 },
  { id: 'img2img', label: '图生图', icon: ImagePlus, denoise: 0.72 },
  { id: 'inpaint', label: '局部重绘', icon: Brush, denoise: 0.85 },
];

export function PromptEditor({ form, updateForm, onOpenLayout, onOpenBatch, onOpenPrompts, onOpenLora }) {
  const tools = [
    ['坐标排版', LayoutGrid, onOpenLayout],
    ['分镜解析', FileText, onOpenBatch],
    ['动漫词库', BookOpen, onOpenPrompts],
    ['找 LoRA', Layers, onOpenLora],
  ];

  return (
    <>
      <div className="ms-seg draw-modes" role="group" aria-label="生成模式">
        {modes.map(({ id, label, icon: Icon, denoise }) => (
          <button
            type="button" key={id} className={`ms-seg-btn${form.mode === id ? ' active' : ''}`}
            aria-pressed={form.mode === id}
            onClick={() => updateForm({
              mode: id,
              denoise: id === 'txt2img' || form.denoise >= 0.99 ? denoise : form.denoise,
            })}
          >
            <Icon size={15} /> {label}
          </button>
        ))}
      </div>
      <div className="draw-prompt">
        <textarea
          className="ms-textarea" aria-label="正向提示词 / 画面描述" rows={4}
          value={form.prompt} onChange={(event) => updateForm({ prompt: event.target.value })}
          placeholder="输入英文/中文画面描述…"
        />
        <div className="draw-tools" role="group" aria-label="提示词工具">
          {tools.map(([label, Icon, action]) => (
            <button key={label} type="button" className="ms-btn ms-btn-ghost" onClick={action} title={label}>
              <Icon size={14} /> {label}
            </button>
          ))}
        </div>
      </div>
    </>
  );
}

export function PromptOptions({ form, updateForm, artistEntries, selectedArtistId, onSelectArtist, onOpenArtists }) {
  const artist = artistEntries.find((item) => item.id === selectedArtistId);
  const summary = [artist?.name, form.negative_prompt.trim()].filter(Boolean).join(' · ');

  return (
    <details className="draw-section">
      <summary>
        <Palette size={15} /> 负向提示词与画师串
        <span className="draw-value" title={summary}>{summary}</span>
        <ChevronDown className="draw-chevron" size={15} />
      </summary>
      <div className="draw-fields">
        <label>
          <span className="ms-label">负向提示词（Negative）</span>
          <textarea
            className="ms-textarea" value={form.negative_prompt} rows={2}
            onChange={(event) => updateForm({ negative_prompt: event.target.value })}
            placeholder="低质量、变形、多余手指等"
          />
        </label>
        <div className="draw-artist">
          <label className="ms-label" htmlFor="draw-artist">画师串</label>
          <select
            id="draw-artist" className="ms-select" value={selectedArtistId || ''}
            onChange={(event) => onSelectArtist(event.target.value || null)}
          >
            <option value="">不使用画师串</option>
            {artistEntries.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
          <button type="button" className="ms-btn ms-btn-sm" onClick={onOpenArtists}>
            <Palette size={14} /> 管理（{artistEntries.length}）
          </button>
        </div>
        {artist && (
          <details className="draw-effective">
            <summary>查看实际提交的完整提示词</summary>
            <p>{applyArtistPrompt(form.prompt, artist)}</p>
          </details>
        )}
      </div>
    </details>
  );
}
