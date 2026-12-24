import React, { useEffect, useRef, useState } from 'react';
import { ArrowRight, CheckCircle2, Loader2, RotateCcw, X } from 'lucide-react';
import { StudioApi } from '../api.js';
import { civitai } from '../civitaiLora.js';
import { compareReproduction, inspectReproduction, reproductionTarget } from '../reproduction.js';
import '../styles/reproduction.css';

const checks = {
  checkWorkflow: StudioApi.checkWorkflow,
  getWorkflowForm: StudioApi.getWorkflowForm,
  checkNode: civitai.check,
};

export default function ReproductionModal({ request, onClose, onApply }) {
  const { source, workflow, nodes, selected, status, poolKnown } = request;
  const dialog = useRef(null);
  const [node, setNode] = useState(selected);
  const [result, setResult] = useState(null);
  const target = reproductionTarget(node, nodes, poolKnown, status);
  const options = nodes.filter(n => n.enabled !== false && n.capabilities?.includes('image'));
  const originalNode = nodes.find(n => n.id === source.node)?.name || source.node;
  const { form, hash } = source;
  const mode = { txt2img: '文生图', img2img: '图生图', inpaint: '局部重绘' }[form.mode];
  const workflowName = source.knownWorkflow ? source.workflow || '内置 MOSS' : '未记录';
  const canApply = form.prompt || form.width || form.height || form.seed || form.steps || source.initImage;

  useEffect(() => {
    const element = dialog.current;
    element.showModal();
    return () => element.close();
  }, []);

  useEffect(() => {
    let cancelled = false;
    const current = { ...request, target: reproductionTarget(node, nodes, poolKnown, status) };
    inspectReproduction(source, current, checks)
      .catch(() => compareReproduction(source, current))
      .then(report => { if (!cancelled) setResult(report); });
    return () => { cancelled = true; };
  }, [request, node]);

  return (
    <dialog ref={dialog} aria-labelledby="reproduce-title" className="ms-reproduce" onCancel={onClose}
      onClick={event => { if (event.target === dialog.current) onClose(); }}>
      <div className="ms-modal">
        <div className="ms-modal-head">
          <h2 id="reproduce-title"><RotateCcw size={16} /> 复现检查</h2>
          <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" aria-label="关闭" onClick={onClose}><X size={16} /></button>
        </div>
        <div className="ms-modal-body ms-stack">
          <div className="ms-row">
            <span className="ms-tag accent">{mode}</span>
            {form.width && form.height && <span className="ms-tag">{form.width} × {form.height}</span>}
            {form.steps && <span className="ms-tag">{form.steps} 步</span>}
            {form.cfg_scale != null && <span className="ms-tag">CFG {form.cfg_scale}</span>}
            <span className="ms-tag ms-mono">种子 {form.seed || '随机'}</span>
            {form.upscale && <span className="ms-tag">2× 放大</span>}
          </div>
          {form.prompt && <p className="ms-reproduce-prompt">{form.prompt}</p>}
          <dl>
            <dt>原节点</dt>
            <dd>{source.node === 'primary' ? '主引擎 · ' + source.provider : originalNode || '未记录'}</dd>
            <dt><label htmlFor="reproduce-node">目标节点</label></dt>
            <dd>
              {options.length || selected ? (
                <select id="reproduce-node" className="ms-select" value={node}
                  onChange={event => { setResult(null); setNode(event.target.value); }}>
                  <option value="">自动调度</option>
                  <option value="primary">主引擎 · {request.provider}</option>
                  {selected && selected !== 'primary' && !options.some(n => n.id === selected) &&
                    <option value={selected} disabled>已选节点不可用</option>}
                  {options.map(n => <option key={n.id} value={n.id}>{n.name || n.id}{n.health?.online ? '' : '（离线）'}</option>)}
                </select>
              ) : target.name}
            </dd>
            <dt>工作流</dt>
            <dd>{workflowName}{hash && <code title={hash}> · {hash.slice(0, 10)}</code>}
              {result && <><ArrowRight size={13} />{workflow.active || '内置 MOSS'}
                {result.hash && <code title={result.hash}> · {result.hash.slice(0, 10)}</code>}</>}
            </dd>
            <dt>底模</dt>
            <dd>{source.models.base || '未记录'}{result && <><ArrowRight size={13} />{result.models.base || '待核验'}</>}</dd>
            <dt>原 LoRA</dt>
            <dd>{source.loras.map((slot, index) => <div key={index}>
              {slot.lora_name} · {slot.enabled === false ? '已停用' : slot.strength_model ?? 1}
            </div>)}
              {source.models.lora && <div>{source.models.lora} · 内置</div>}
              {!source.loras.length && !source.models.lora && (source.hasSnapshot ? '无附加槽位' : '未记录')}
            </dd>
          </dl>
          <div aria-live="polite">
            {!result ? <div className="ms-alert info"><Loader2 size={15} className="ms-spin" /> 正在核对工作流和模型…</div> :
              result.warnings.length ? (
                <div className="ms-alert warn">
                  <div><strong>复现前请核对</strong>
                    <ul>{result.warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>
                  </div>
                </div>
              ) : <div className="ms-alert good"><CheckCircle2 size={15} /> 已核对的参数和依赖一致</div>}
          </div>
          <p className="ms-hint">
            {canApply ? '确认后将替换创作台草稿和附加 LoRA，生成数量设为 1 张。' : '该作品没有可复用的生成参数，可从作品预览进入图生图。'}
            {node !== selected && '将使用所选节点。'}不会自动开机、下载或提交任务。即使种子相同，跨硬件也不保证像素完全一致。
          </p>
        </div>
        <div className="ms-modal-foot">
          <button type="button" className="ms-btn" onClick={onClose}>取消</button>
          <button type="button" className="ms-btn ms-btn-primary" disabled={!result || !canApply}
            onClick={() => onApply(source, result.slots, node)}>
            载入草稿 <ArrowRight size={14} />
          </button>
        </div>
      </div>
    </dialog>
  );
}
