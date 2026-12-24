import React, { useRef, useState } from 'react';
import { ChevronDown, Layers, SlidersHorizontal } from 'lucide-react';
import CivitaiLoraDrawer from '../components/CivitaiLoraDrawer.jsx';
import ModelSwitcherBar from '../components/ModelSwitcherBar.jsx';
import { PromptEditor, PromptOptions } from '../components/draw/PromptEditor.jsx';
import ReferenceImage from '../components/draw/ReferenceImage.jsx';
import GenerateControls from '../components/draw/GenerateControls.jsx';
import DrawParameters from '../components/draw/DrawParameters.jsx';
import LoraSlots from '../components/draw/LoraSlots.jsx';
import PreviewStage from '../components/draw/PreviewStage.jsx';
import '../styles/draw.css';

export default function DrawPage({
  form, setForm, initImage, setInitImage, maskImage, setMaskImage,
  loraSlots, setLoraSlots, nodeId, nodeName, onUseLoraWorkflow, onWorkflowAdded,
  profileId, onSelectProfile, tier, setTier, artistEntries, selectedArtistId, onSelectArtist,
  workflowState, activeJob, queueCount, latestImage, sessionHistory, status,
  onSubmitGenerate, onCancelActive, onOpenLayout, onOpenBatch, onOpenPrompts,
  onOpenArtists, onOpenMaskEditor, onOpenLightbox, onSendImageToEdit, onGoTab, onToast,
}) {
  const [mobileParamsOpen, setMobileParamsOpen] = useState(false);
  const [loraOpen, setLoraOpen] = useState(false);
  const [modelSwitcherBusy, setModelSwitcherBusy] = useState(false);
  const [readingImage, setReadingImage] = useState(false);
  const composer = useRef(null);
  const slotsPanel = useRef(null);
  const updateForm = (patch) => setForm((prev) => ({ ...prev, ...patch }));
  const openLora = () => setLoraOpen(true);

  const sendToEdit = async (item, mode) => {
    await onSendImageToEdit?.(item, mode);
    if (mode === 'img2img') {
      requestAnimationFrame(() => requestAnimationFrame(() => {
        const grid = composer.current?.closest('.ms-draw-grid');
        const controls = grid?.querySelector('.draw-controls');
        const preview = grid?.querySelector('.draw-preview');
        const stacked = controls && preview
          && preview.getBoundingClientRect().top >= controls.getBoundingClientRect().bottom;
        if (composer.current?.querySelector('.draw-reference') && stacked) {
          composer.current.scrollIntoView({ block: 'start', behavior: 'instant' });
        }
      }));
    }
  };

  const focusSlot = (slot) => {
    const index = loraSlots.indexOf(slot);
    setLoraOpen(false);
    setMobileParamsOpen(true);
    slotsPanel.current.open = true;
    requestAnimationFrame(() => slotsPanel.current?.querySelector(`#draw-lora-${index}`)?.focus());
  };

  return (
    <>
      <div className="ms-draw">
        <div className="ms-draw-grid">
          <section className="draw-controls" aria-label="绘图设置">
            <div className="draw-composer" ref={composer}>
              <PromptEditor
                form={form} updateForm={updateForm} onOpenLayout={onOpenLayout}
                onOpenBatch={onOpenBatch} onOpenPrompts={onOpenPrompts} onOpenLora={openLora}
              />
              {form.mode !== 'txt2img' && (
                <ReferenceImage
                  form={form} updateForm={updateForm} initImage={initImage} setInitImage={setInitImage}
                  maskImage={maskImage} setMaskImage={setMaskImage} onOpenMaskEditor={onOpenMaskEditor}
                  onToast={onToast} readingImage={readingImage} setReadingImage={setReadingImage}
                />
              )}
              <GenerateControls
                form={form} updateForm={updateForm} profileId={profileId} initImage={initImage}
                maskImage={maskImage} readingImage={readingImage} modelSwitcherBusy={modelSwitcherBusy} activeJob={activeJob}
                status={status} onSubmitGenerate={onSubmitGenerate} onCancelActive={onCancelActive} onToast={onToast}
              />
            </div>
            <PromptOptions
              form={form} updateForm={updateForm} artistEntries={artistEntries}
              selectedArtistId={selectedArtistId} onSelectArtist={onSelectArtist} onOpenArtists={onOpenArtists}
            />
            <button
              type="button" className="ms-param-mobile-bar" aria-controls="draw-parameters"
              aria-expanded={mobileParamsOpen} onClick={() => setMobileParamsOpen((open) => !open)}
            >
              <SlidersHorizontal size={15} /> 参数
              <span className="draw-value">
                {form.width}×{form.height} · {form.steps}步 · CFG {form.cfg_scale}
                {loraSlots.length > 0 && ` · ${loraSlots.length} LoRA`}
              </span>
              <ChevronDown className="draw-chevron" size={15} />
            </button>
            <div id="draw-parameters" className={`ms-param-body${mobileParamsOpen ? '' : ' mobile-collapsed'}`}>
              <DrawParameters
                form={form} updateForm={updateForm} profileId={profileId}
                onSelectProfile={onSelectProfile} tier={tier} setTier={setTier}
              />
              <LoraSlots
                panelRef={slotsPanel} slots={loraSlots} setSlots={setLoraSlots} onOpenLora={openLora}
              />
            </div>
            <div className="draw-workflow">
              <button type="button" className="ms-btn ms-btn-ghost draw-workflow-link" onClick={() => onGoTab('workflows')}>
                <Layers size={14} />
                <span title={workflowState.active}>{workflowState.active || '内置 MOSS'}</span>
                {workflowState.draft ? <span className="ms-tag">本次绘图</span> : workflowState.active && (
                  <span className={`ms-tag ${workflowState.runtime_verified ? 'good' : 'warn'}`}>
                    {workflowState.runtime_verified ? '已生效' : '待恢复'}
                  </span>
                )}
              </button>
              {workflowState.draft ? (
                <button type="button" className="ms-btn ms-btn-sm" onClick={() => onUseLoraWorkflow(null)}>
                  恢复原工作流与槽位
                </button>
              ) : (
                <ModelSwitcherBar
                  kind="media" nodeId={nodeId} workflowName={workflowState.active || ''}
                  onBusyChange={setModelSwitcherBusy} onToast={onToast}
                />
              )}
            </div>
          </section>
          <PreviewStage
            width={form.width} height={form.height} updateForm={updateForm} activeJob={activeJob}
            queueCount={queueCount} latestImage={latestImage} sessionHistory={sessionHistory}
            onOpenLightbox={onOpenLightbox} onSendImageToEdit={sendToEdit} onGoTab={onGoTab}
          />
        </div>
      </div>
      {loraOpen && (
        <CivitaiLoraDrawer
          key={JSON.stringify([nodeId, workflowState.active, workflowState.workflow_hash])}
          nodeId={nodeId} nodeName={nodeName} workflow={workflowState.active} steps={Number(form.steps) || 8}
          names={workflowState.names || []} onUseLoraWorkflow={onUseLoraWorkflow} onWorkflowAdded={onWorkflowAdded}
          prompt={form.prompt} setForm={setForm} slots={loraSlots} setSlots={setLoraSlots}
          onClose={() => setLoraOpen(false)} onFocusSlot={focusSlot}
        />
      )}
    </>
  );
}
