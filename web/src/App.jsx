import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Square, ChevronRight, Download, Loader2 } from 'lucide-react';
import StudioNavigation from './components/StudioNavigation.jsx';
import CreationToolbar from './components/CreationToolbar.jsx';
import SettingsCenter from './pages/SettingsCenter.jsx';
import { providerLabels } from './notebookChannels.js';
import {
  StudioApi,
  extractFilenameFromUrl,
  generateWithProgress,
  readEdgeConfig,
  resolveGalleryImageUrl,
  resolveGalleryPreviewUrl,
  resolveGalleryThumbUrl,
} from './api.js';
import { MOSS_PROFILES, parseAndExpandSeeds } from './mossPresets.js';
import { buildLoraOverridesPayload, buildStoryboardLoraPayload, mergeWorkflowLoraSlots } from './loraSlots.js';
import { preflightLoras } from './civitaiLora.js';
import { appendTagDedup, applyArtistPrompt, applyStyleTemplate, resolveArtistReuse } from './promptTools.js';
import {
  createRecentResultsController,
  extractRecentFilename,
  galleryRecordIdentity,
  mergeRecentItemsIntoHistory,
  mergeSingleResultIntoHistory,
} from './recentResults.js';
import DrawPage from './pages/DrawPage.jsx';
import VideoPage from './pages/VideoPage.jsx';
import ChatPage from './pages/ChatPage.jsx';
import ExternalImages from './pages/ExternalImages.jsx';
import ExternalSettings from './components/ExternalSettings.jsx';
import CharacterCards from './components/CharacterCards.jsx';
import { creativePrompt, normalizeWorkflowForm } from './studioUtils.js';
import { buildImageTemplateWorkflow } from './imageWorkflows.js';
import { isVideoMedia } from './mediaUtils.js';
import { reuseVideoSettings } from './videoConfig.js';
import QueuePage from './pages/QueuePage.jsx';
import WorkflowsPage from './pages/WorkflowsPage.jsx';
import GalleryPage from './pages/GalleryPage.jsx';
import ProbePage from './pages/ProbePage.jsx';
import TemplatesPage from './pages/TemplatesPage.jsx';
import MossLayoutModal from './components/MossLayoutModal.jsx';
import BatchParserModal from './components/BatchParserModal.jsx';
import PromptLibraryDrawer from './components/PromptLibraryDrawer.jsx';
import ArtistLibraryModal from './components/ArtistLibraryModal.jsx';
import LightboxModal from './components/LightboxModal.jsx';
import ReproductionModal from './components/ReproductionModal.jsx';
import { findWorkSnapshot, freezeReproduction, reproductionSource, reproductionTarget } from './reproduction.js';
import MaskEditorModal from './components/MaskEditorModal.jsx';
import CloudGalleryModal from './components/CloudGalleryModal.jsx';
import NodeDownloadModal from './components/NodeDownloadModal.jsx';
import ModelDeployDialog from './components/ModelDeployDialog.jsx';
import { resumeDeployment } from './modelDeployment.js';
import DriveModelsModal from './components/DriveModelsModal.jsx';

const DRAFT_KEY = 'koma.studio.draft.v2';
const ARTIST_SEL_KEY = 'koma.artist.selected.v2';
const MEDIA_NODE_KEY = 'koma.route.media_node.v1';
const LLM_NODE_KEY = 'koma.route.llm_node.v1';
const DEFAULT_FORM = {
  mode: 'txt2img',
  prompt: '',
  negative_prompt: '',
  width: 1024,
  height: 1024,
  steps: 8,
  cfg_scale: 1.0,
  lora_strength: 1.0,
  shift: 3.0,
  denoise: 0.72,
  grow_mask_by: 6,
  seed: '',
  upscale: false,
  count: 1,
};

function loadDraft() {
  try {
    const parsed = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null');
    return parsed && typeof parsed === 'object' ? { ...DEFAULT_FORM, ...parsed } : { ...DEFAULT_FORM };
  } catch {
    return { ...DEFAULT_FORM };
  }
}

export default function App() {
  const edgeConfig = useMemo(() => readEdgeConfig(), []);
  const isCloudflare = edgeConfig.deployment === 'cloudflare';

  const [tab, setTab] = useState('draw');
  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'instant' });
  }, [tab]);
  const [creationMode, setCreationMode] = useState('image');
  const [external, setExternal] = useState(null);
  const [externalError, setExternalError] = useState('');
  const [externalOpen, setExternalOpen] = useState(false);
  const [externalCount, setExternalCount] = useState(0);
  const [routes, setRoutes] = useState({ image: false, chat: false });
  const externalImage = routes.image && external?.image;
  const externalChat = routes.chat && external?.chat;
  useEffect(() => {
    let active = true;
    StudioApi.getExternal().then(data => { if (active) setExternal(data); })
      .catch(error => { if (active) setExternalError(error.message); });
    return () => { active = false; };
  }, []);
  const [mediaIntent, setMediaIntent] = useState(null);
  // A template is applied once. Returning from the queue should keep edits to the video draft.
  useEffect(() => {
    if (mediaIntent?.settings && tab === 'draw' && creationMode === 'video') setMediaIntent(null);
  }, [mediaIntent, tab, creationMode]);
  const [batchSource, setBatchSource] = useState('');
  const [characterCard, setCharacterCard] = useState(null);
  const [prefillLlmTemplate, setPrefillLlmTemplate] = useState(null);
  const [form, setForm] = useState(loadDraft);
  const [initImage, setInitImage] = useState('');
  const [editParent, setEditParent] = useState(null);
  const [maskImage, setMaskImage] = useState('');
  const [workflowSlots, setWorkflowSlots] = useState([]);
  const [loraDraft, setLoraDraft] = useState(null);
  const loraSlots = loraDraft?.slots || workflowSlots;
  const setLoraSlots = loraDraft
    ? update => setLoraDraft(previous => previous && { ...previous, slots: update(previous.slots) })
    : setWorkflowSlots;
  const [profileId, setProfileId] = useState('dmd8');
  const [tier, setTier] = useState('std');
  const [undoPrompt, setUndoPrompt] = useState(null);

  const [status, setStatus] = useState({ phase: 'checking', runtime_provider: edgeConfig.currentProvider || 'kaggle' });
  const [powerData, setPowerData] = useState(null);
  const [engineSetup, setEngineSetup] = useState(null);
  const [notebookEntry, setNotebookEntry] = useState(null);
  const [templateHardwareNode, setTemplateHardwareNode] = useState(null);
  const [poolNodes, setPoolNodes] = useState([]);
  const [poolKnown, setPoolKnown] = useState(false);
  const [mediaNodeId, setMediaNodeId] = useState(() => {
    try { return localStorage.getItem(MEDIA_NODE_KEY) || ''; } catch { return ''; }
  });
  const [llmNodeId, setLlmNodeId] = useState(() => {
    try { return localStorage.getItem(LLM_NODE_KEY) || ''; } catch { return ''; }
  });
  const [switchingProvider, setSwitchingProvider] = useState(false);
  const [workflowState, setWorkflowState] = useState({ names: [], active: null, online: false, runtime_verified: false, sync_state: 'builtin' });
  const drawWorkflow = loraDraft ? { ...workflowState, active: loraDraft.wf, workflow_hash: loraDraft.hash, draft: true } : workflowState;

  const [artistEntries, setArtistEntries] = useState([]);
  const [artistRevision, setArtistRevision] = useState(0);
  const [artistSyncNote, setArtistSyncNote] = useState('正在读取画师串库…');
  const [selectedArtistId, setSelectedArtistId] = useState(() => {
    try { return localStorage.getItem(ARTIST_SEL_KEY) || null; } catch { return null; }
  });
  const selectArtist = useCallback((id) => {
    setSelectedArtistId(id);
    try {
      if (id) localStorage.setItem(ARTIST_SEL_KEY, id);
      else localStorage.removeItem(ARTIST_SEL_KEY);
    } catch {}
  }, []);

  const [galleryItems, setGalleryItems] = useState([]);
  const [galleryProjects, setGalleryProjects] = useState([]);
  const [galleryLoading, setGalleryLoading] = useState(false);
  const [cloudGalleryConfig, setCloudGalleryConfig] = useState(null);
  const cloudConfigRef = useRef(null);
  const [sessionHistory, setSessionHistory] = useState([]);
  const [latestImage, setLatestImage] = useState(null);

  const [jobs, setJobs] = useState([]);
  const [durableQueue, setDurableQueue] = useState(false);
  const [queueConcurrency, setQueueConcurrency] = useState(1);
  const [queueMaxConcurrency, setQueueMaxConcurrency] = useState(1);
  const [bgDownloads, setBgDownloads] = useState([]);
  const [bgDownloadsLoading, setBgDownloadsLoading] = useState(false);
  const seenDoneDownloadIdsRef = useRef(new Set());
  const downloadsHydratedRef = useRef(false);
  const seenDoneQueueIdsRef = useRef(new Set());
  const queueHydratedRef = useRef(false);
  const abortMapRef = useRef(new Map());
  const runningRef = useRef(false);
  const deletedGalleryIdsRef = useRef(new Set());
  const prevPhaseRef = useRef(null);
  const statusPhaseRef = useRef('checking');
  const hydrateGalleryItemRef = useRef(null);
  const refreshGalleryRef = useRef(null);
  const recentControllerRef = useRef(null);

  const [layoutOpen, setLayoutOpen] = useState(false);
  const [batchOpen, setBatchOpen] = useState(false);
  const [promptsOpen, setPromptsOpen] = useState(false);
  const [artistsOpen, setArtistsOpen] = useState(false);
  const [maskOpen, setMaskOpen] = useState(false);
  const [cloudModalOpen, setCloudModalOpen] = useState(false);
  const [downloadNode, setDownloadNode] = useState(null);
  const [deployTarget, setDeployTarget] = useState(() => !isCloudflare && !globalThis.KOMA_DEMO_MODE ? resumeDeployment() : null);
  const [deployedChatModel, setDeployedChatModel] = useState(null);
  const [driveModalNodes, setDriveModalNodes] = useState(null);
  const [lightboxItem, setLightboxItem] = useState(null);
  const [reproduction, setReproduction] = useState(null);
  const [toasts, setToasts] = useState([]);

  const addToast = useCallback((message, tone = 'normal') => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    setToasts((prev) => [...prev.slice(-3), { id, message, tone }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3600);
  }, []);

  // Persist draft cleanly
  useEffect(() => {
    try {
      localStorage.setItem(DRAFT_KEY, JSON.stringify(form));
    } catch {}
  }, [form]);

  const currentProvider = status?.runtime_provider || edgeConfig.currentProvider || 'kaggle';
  const providerLinks = useMemo(() => {
    const raw = status?.provider_links || {};
    const fromEdge = edgeConfig?.providerBases
      ? Object.fromEntries(Object.entries(edgeConfig.providerBases).map(([k, v]) => [k, v.replace(/\/$/, '') + '/']))
      : {};
    return { ...fromEdge, ...raw };
  }, [status?.provider_links, edgeConfig]);

  // Poll status & power settings
  const refreshStatus = useCallback(async () => {
    try {
      const [st, pw, nd] = await Promise.all([
        StudioApi.getStatus(),
        StudioApi.getPowerSettings().catch(() => null),
        StudioApi.listStudioItems('nodes').catch(() => null),
      ]);
      setStatus(st);
      setPowerData(pw);
      setPoolKnown(Array.isArray(nd?.items));
      if (Array.isArray(nd?.items)) setPoolNodes(nd.items);
    } catch {}
  }, []);

  const selectMediaNode = useCallback((nextId) => {
    setMediaNodeId(nextId);
    try {
      if (nextId) localStorage.setItem(MEDIA_NODE_KEY, nextId);
      else localStorage.removeItem(MEDIA_NODE_KEY);
    } catch {}
  }, []);

  const selectLlmNode = useCallback((nextId) => {
    setLlmNodeId(nextId);
    try {
      if (nextId) localStorage.setItem(LLM_NODE_KEY, nextId);
      else localStorage.removeItem(LLM_NODE_KEY);
    } catch {}
  }, []);

  const refreshWorkflows = useCallback(async () => {
    try {
      const wf = await StudioApi.listWorkflows();
      setWorkflowState(wf);
      if (wf.active) {
        const rep = await StudioApi.checkWorkflow({ name: wf.active }).catch(() => null);
        const slots = rep?.lora_slots || rep?.report?.lora_slots || [];
        setWorkflowSlots((prev) => mergeWorkflowLoraSlots(slots, prev));
      } else {
        setWorkflowSlots((prev) => mergeWorkflowLoraSlots([], prev));
      }
    } catch {}
  }, []);

  const refreshServerQueue = useCallback(async () => {
    try {
      const data = await StudioApi.listQueue(100);
      if (!data || !Array.isArray(data.items)) return false;
      setDurableQueue(true);
      setQueueConcurrency(Number(data.concurrency || 1));
      setQueueMaxConcurrency(Number(data.max_concurrency || 1));
      setJobs(data.items);

      if (!queueHydratedRef.current) {
        queueHydratedRef.current = true;
        for (const item of data.items) {
          if (item.status === 'done') seenDoneQueueIdsRef.current.add(item.id);
        }
      } else {
        let newlyDone = null;
        for (const item of data.items) {
          if (item.status === 'done' && !seenDoneQueueIdsRef.current.has(item.id)) {
            seenDoneQueueIdsRef.current.add(item.id);
            if (!newlyDone && item.result) newlyDone = item.result;
          }
        }
        if (newlyDone) {
          const hydrated = hydrateGalleryItemRef.current ? hydrateGalleryItemRef.current(newlyDone) : newlyDone;
          setLatestImage(hydrated);
          setSessionHistory((prev) => mergeSingleResultIntoHistory(prev, hydrated, { maxItems: 30 }));
          void refreshGalleryRef.current?.();
          addToast('服务端队列任务生成完成', 'good');
        }
      }
      return true;
    } catch {
      return false;
    }
  }, [addToast]);

  const refreshArtists = useCallback(async () => {
    try {
      const data = await StudioApi.getArtistLibrary();
      setArtistEntries(data.entries || []);
      setArtistRevision(data.revision ?? 0);
      setArtistSyncNote('已同步 · Kaggle 与 Colab 共用');
    } catch (err) {
      setArtistSyncNote('暂不可达：' + err.message);
    }
  }, []);

  const hydrateGalleryItem = useCallback((item) => {
    const provider = item?.provider || currentProvider || 'kaggle';
    const enriched = { ...item, provider };
    return {
      ...enriched,
      url: resolveGalleryImageUrl(enriched, currentProvider, edgeConfig),
      thumbUrl: resolveGalleryThumbUrl(enriched, currentProvider, edgeConfig),
      previewUrl: resolveGalleryPreviewUrl(enriched, currentProvider, edgeConfig),
      tags: Array.isArray(enriched.tags) ? enriched.tags : [],
      project: enriched.project || '',
    };
  }, [currentProvider, edgeConfig]);

  const openMediaPreview = useCallback(item => {
    setLightboxItem(isVideoMedia(item) ? hydrateGalleryItem(item) : item);
  }, [hydrateGalleryItem]);

  const refreshProjects = useCallback(async () => {
    try {
      const data = await StudioApi.listProjects();
      if (Array.isArray(data?.projects)) {
        setGalleryProjects(data.projects);
      }
    } catch {}
  }, []);

  const refreshCloudConfig = useCallback(async () => {
    try {
      const cfg = await StudioApi.getCloudGalleryConfig();
      if (cfg && typeof cfg === 'object') {
        setCloudGalleryConfig(cfg);
      }
    } catch {}
  }, []);

  useEffect(() => {
    cloudConfigRef.current = cloudGalleryConfig;
  }, [cloudGalleryConfig]);

  const refreshGallery = useCallback(async () => {
    setGalleryLoading(true);
    try {
      const data = await StudioApi.getGallery(200, 0);
      const list = (data.items || []).map(hydrateGalleryItem);
      setGalleryItems(list);
      if (Array.isArray(data.projects)) {
        setGalleryProjects(data.projects);
      } else {
        void refreshProjects();
      }
      setLightboxItem((prev) => {
        if (!prev?.name) return prev;
        const found = list.find(
          (g) => g.name === prev.name && (g.provider || currentProvider) === (prev.provider || currentProvider),
        );
        return found || prev;
      });
    } catch (err) {
      addToast('读取图库失败：' + err.message, 'bad');
    } finally {
      setGalleryLoading(false);
    }
  }, [hydrateGalleryItem, refreshProjects, currentProvider, addToast]);

  useEffect(() => {
    hydrateGalleryItemRef.current = hydrateGalleryItem;
  }, [hydrateGalleryItem]);

  useEffect(() => {
    refreshGalleryRef.current = refreshGallery;
  }, [refreshGallery]);

  useEffect(() => {
    statusPhaseRef.current = status?.phase || 'checking';
  }, [status?.phase]);

  if (!recentControllerRef.current) {
    recentControllerRef.current = createRecentResultsController({
      fetchRecent: () => StudioApi.getRecentResults(),
      onSyncItems: (items, skipJob) => {
        let added = 0;
        const mapper = hydrateGalleryItemRef.current;
        setSessionHistory((prev) => {
          const merged = mergeRecentItemsIntoHistory(prev, items, {
            skipJob,
            deletedIds: deletedGalleryIdsRef.current,
            maxItems: 30,
            mapItem: mapper ? (record) => mapper(record) : null,
          });
          added = merged.addedCount;
          return merged.addedCount > 0 ? merged.history : prev;
        });
        if (added > 0 && typeof refreshGalleryRef.current === 'function') {
          void refreshGalleryRef.current();
        }
      },
    });
  }

  const syncRecentResults = useCallback((skipJob = null) => {
    return recentControllerRef.current.sync(skipJob);
  }, []);

  useEffect(() => {
    const phase = status?.phase || 'checking';
    if (phase === 'ready' && prevPhaseRef.current !== 'ready') {
      void syncRecentResults();
    }
    prevPhaseRef.current = phase;
  }, [status?.phase, syncRecentResults]);

  const refreshEngineSetup = useCallback(async () => {
    if (isCloudflare) return;
    try {
      const cfg = await StudioApi.getEngineSetup();
      if (cfg && typeof cfg === 'object') {
        setEngineSetup(cfg);
      }
    } catch {}
  }, [isCloudflare]);

  const handleSwitchProvider = useCallback(async (targetProvider) => {
    setNotebookEntry(null);
    if (targetProvider === currentProvider) {
      setTab('engine');
      return;
    }
    const href = providerLinks[targetProvider];
    if (href) {
      window.location.assign(href);
      return;
    }
    if (!status?.single_panel_switch && !engineSetup?.editable) {
      addToast(`当前部署仅启用了 ${providerLabels[currentProvider] || currentProvider}，请前往渠道设置启用双平台`, 'bad');
      setTab('engine');
      return;
    }
    if (switchingProvider) return;
    setSwitchingProvider(true);
    try {
      const res = await StudioApi.switchProvider(targetProvider);
      if (res?.status) setStatus(res.status);
      if (res?.setup) setEngineSetup(res.setup);
      await refreshStatus();
      const label = targetProvider === 'colab' ? 'Colab' : 'Kaggle';
      const configured = targetProvider === 'colab' ? res?.setup?.colab?.configured : res?.setup?.kaggle?.configured;
      const hasForceUrl = Boolean(res?.setup?.force_url);
      addToast(
        configured || hasForceUrl
          ? `已切换至 ${label} GPU 引擎`
          : `已切换至 ${label}（请配置凭据或直连网关地址）`,
        'good',
      );
      if (!configured && !hasForceUrl) {
        setTab('engine');
      }
    } catch (err) {
      addToast(`切换平台失败：${err.message}`, 'bad');
    } finally {
      setSwitchingProvider(false);
    }
  }, [currentProvider, providerLinks, status?.single_panel_switch, engineSetup?.editable, switchingProvider, refreshStatus, addToast]);

  const handleSelectChannel = useCallback((channelId) => {
    if (channelId === 'modelscope' || channelId === 'amd') {
      setNotebookEntry({ provider: channelId });
      setTab('engine');
      return;
    }
    setNotebookEntry(null);
    void handleSwitchProvider(channelId);
  }, [handleSwitchProvider]);

  const handleSaveEngineSetup = useCallback(async (payload) => {
    const res = await StudioApi.saveEngineSetup(payload);
    if (res?.status) setStatus(res.status);
    if (res?.setup) setEngineSetup(res.setup);
    await refreshStatus();
    if (res?.warnings?.length) {
      addToast(res.warnings[0], 'normal');
    } else if (res?.batch_rebuilt) {
      addToast('引擎凭据已保存，Kaggle 自动开机 Notebook 已生成', 'good');
    } else {
      addToast('引擎配置已保存并生效', 'good');
    }
    return res;
  }, [refreshStatus, addToast]);

  useEffect(() => {
    void refreshStatus();
    void refreshEngineSetup();
    void refreshWorkflows();
    void refreshArtists();
    void refreshGallery();
    void refreshCloudConfig();
    void refreshServerQueue();
    const timer = setInterval(() => {
      if (!document.hidden) void refreshStatus();
    }, 5000);
    const onVisibilityChange = () => {
      if (!document.hidden) {
        void refreshStatus();
        void refreshServerQueue();
        if (statusPhaseRef.current === 'ready') {
          void syncRecentResults();
        }
      }
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [refreshStatus, refreshEngineSetup, refreshWorkflows, refreshArtists, refreshGallery, refreshCloudConfig, refreshServerQueue, syncRecentResults]);

  // Poll server-side persistent queue (fast 2s while active/queued, 10s when idle)
  useEffect(() => {
    if (!durableQueue) return undefined;
    const hasActive = jobs.some((j) => j.status === 'running' || j.status === 'queued');
    const intervalMs = hasActive ? 2000 : 10000;
    const timer = setInterval(() => {
      if (!document.hidden) void refreshServerQueue();
    }, intervalMs);
    return () => clearInterval(timer);
  }, [durableQueue, jobs, refreshServerQueue]);

  // Profile selection
  const handleSelectProfile = (id) => {
    const prof = MOSS_PROFILES[id];
    if (!prof) return;
    setProfileId(id);
    setForm((prev) => ({
      ...prev,
      steps: prof.defaults.steps,
      cfg_scale: prof.defaults.cfg_scale,
      shift: prof.defaults.shift,
      lora_strength: prof.defaults.lora_strength,
      width: prof.defaults.width,
      height: prof.defaults.height,
    }));
    addToast(`已切换为「${prof.name}」推荐参数`);
  };

  // Enqueue frozen snapshot jobs (prefers server-side persistent queue so jobs survive refresh/offline)
  const enqueueSnapshots = useCallback(async (snapshots, slots = [], draft = false) => {
    const workflowForms = new Map();
    const managedLoras = slots.some(slot => slot.civitai && slot.enabled);
    if (draft && !managedLoras) {
      throw new Error('临时工作流需要启用已核验的 LoRA，或先恢复原工作流');
    }
    for (const wf of new Set(snapshots.filter(snapshot => !managedLoras && !snapshot.lora_context).map(snapshot => snapshot.wf).filter(Boolean))) {
      try { workflowForms.set(wf, normalizeWorkflowForm(await StudioApi.getWorkflowForm(wf))); }
      catch { /* Older GPU runtimes retain their saved workflow inputs. */ }
    }
    snapshots = snapshots.map(snapshot => ({ ...snapshot, ...(workflowForms.has(snapshot.wf) ? { workflow_values: workflowForms.get(snapshot.wf).values } : {}) }));
    try {
      snapshots = await preflightLoras(snapshots, slots, durableQueue);
    } catch (failure) {
      throw new Error(`LoRA 核验失败 · ${failure.message}`);
    }
    snapshots = snapshots.map(snapshot => freezeReproduction(
      snapshot, drawWorkflow, workflowForms.get(snapshot.wf), slots,
      reproductionTarget(snapshot.route_requirements?.node_id, poolNodes, poolKnown, status),
    ));
    if (durableQueue) {
      try {
        const res = await StudioApi.enqueueQueue(
          snapshots.map((snap) => ({
            title: snap.title || `生成任务 · ${snap.width}×${snap.height}`,
            snapshot: { ...snap },
          })),
        );
        if (res?.queue?.items) setJobs(res.queue.items);
        else void refreshServerQueue();
        addToast(
          snapshots.length > 1
            ? `已冻结并提交 ${snapshots.length} 个任务到服务端持久队列`
            : '任务已冻结并提交到服务端持久队列（刷新页面不中断）',
          'good',
        );
        return;
      } catch (err) {
        throw new Error('服务端队列提交失败：' + err.message);
      }
    }
    const created = snapshots.map((snap, idx) => ({
      id: `job-${Date.now().toString(36)}-${idx}-${Math.random().toString(36).slice(2, 6)}`,
      title: snap.title || `生成任务 · ${snap.width}×${snap.height}`,
      status: 'queued',
      progress: null,
      snapshot: { ...snap },
      result: null,
      error: '',
      createdAt: Date.now(),
    }));
    setJobs((prev) => [...created, ...prev].slice(0, 60));
    addToast(created.length > 1 ? `已冻结并加入 ${created.length} 个任务到队列` : '任务已冻结快照并加入队列', 'good');
  }, [durableQueue, refreshServerQueue, addToast, drawWorkflow, poolNodes, poolKnown, status]);

  const handleSubmitGenerate = () => {
    const artist = artistEntries.find((a) => a.id === selectedArtistId) || null;
    const finalPrompt = applyArtistPrompt(form.prompt, artist);
    const count = Math.max(1, Math.min(4, Number(form.count) || 1));
    let seeds;
    try {
      seeds = parseAndExpandSeeds(form.seed, count);
    } catch (err) {
      addToast(err.message, 'bad');
      return;
    }
    const lorasPayload = buildLoraOverridesPayload(loraSlots);
    const mode = form.mode || 'txt2img';
    const batch = seeds.map((itemSeed, i) => ({
      title: count > 1
        ? `连发 #${i + 1}/${count}`
        : mode === 'inpaint'
          ? '局部重绘'
          : mode === 'img2img'
            ? '图生图'
            : (drawWorkflow.active || 'Koma 生图'),
      mode,
      prompt: finalPrompt,
      basePrompt: form.prompt.trim(),
      negative_prompt: form.negative_prompt.trim(),
      width: Number(form.width) || 1024,
      height: Number(form.height) || 1024,
      steps: Number(form.steps) || 8,
      cfg_scale: Number(form.cfg_scale),
      lora_strength: Number(form.lora_strength),
      denoise: mode === 'txt2img' ? 1.0 : Number(form.denoise ?? 0.72),
      grow_mask_by: Number(form.grow_mask_by ?? 6),
      init_image: mode !== 'txt2img' ? initImage : null,
      mask_image: mode === 'inpaint' ? maskImage : null,
      loras: lorasPayload.length ? lorasPayload : null,
      seed: itemSeed,
      upscale: Boolean(form.upscale),
      artist: artist ? { id: artist.id, name: artist.name, prompt: artist.prompt } : null,
      wf: drawWorkflow.active || null,
      ...(mediaNodeId ? { route_requirements: { node_id: mediaNodeId, mode: 'image' } } : {}),
      ...(mode !== 'txt2img' && editParent ? { parent_id: editParent, operation: mode } : { operation: form.upscale ? 'upscale' : 'txt2img' }),
    }));
    void enqueueSnapshots(batch, loraSlots, drawWorkflow.draft).catch(err => addToast(err.message, 'bad'));
  };

  const handleSendToMedia = (item, kind = 'video') => {
    setMediaIntent({ item, kind, asSource: true, token: Date.now() });
    setCreationMode(kind);
    setTab('draw');
  };
  const handleSubmitMedia = async snapshot => {
    if (!durableQueue) throw new Error('服务端持久队列尚未连接');
    try { snapshot = { ...snapshot, workflow_values: normalizeWorkflowForm(await StudioApi.getWorkflowForm(snapshot.wf)).values }; } catch {}
    if (mediaNodeId && !snapshot.route_requirements) {
      snapshot = { ...snapshot, route_requirements: { node_id: mediaNodeId, needs_video: true, mode: 'video' } };
    }
    const response = await StudioApi.enqueueQueue([{ title: snapshot.title, snapshot }]);
    if (response?.queue?.items) setJobs(response.queue.items);
    else await refreshServerQueue();
    addToast('视频 / 精修任务已保存到服务端队列', 'good');
    setTab('queue');
  };
  const handleExtractVideoFrame = async item => {
    try {
      const timestamp = Math.max(0, Number(item.duration_sec || 0) - 1 / Number(item.fps || 24));
      const response = await StudioApi.extractVideoFrames({ source_media: { provider: item.provider || currentProvider, name: item.name }, timestamps_sec: [timestamp] });
      const first = response.items?.[response.items.length - 1];
      if (!first) throw new Error('上游未返回抽帧结果');
      const hydrated = hydrateGalleryItem(first);
      await refreshGallery();
      await handleSendImageToEdit(hydrated, 'img2img');
      setLightboxItem(null);
    } catch (error) { addToast('抽帧失败：' + error.message, 'bad'); }
  };

  // Serial Queue Runner fallback (only runs when backend does not provide server-side /api/queue)
  useEffect(() => {
    if (durableQueue || runningRef.current) return;
    const nextJob = [...jobs].reverse().find((j) => j.status === 'queued');
    if (!nextJob) return;

    runningRef.current = true;
    const controller = new AbortController();
    abortMapRef.current.set(nextJob.id, controller);

    setJobs((prev) => prev.map((j) => (j.id === nextJob.id ? { ...j, status: 'running', progress: { phase: '正在提交至 GPU…' } } : j)));

    const run = async () => {
      const snap = nextJob.snapshot;
      const body = {
        mode: snap.mode || 'txt2img',
        prompt: snap.prompt,
        negative_prompt: snap.negative_prompt,
        width: snap.width,
        height: snap.height,
        steps: snap.steps,
        cfg_scale: snap.cfg_scale,
        lora_strength: snap.lora_strength,
        upscale: snap.upscale,
        n: 1,
        response_format: 'url',
      };
      if (snap.init_image) body.init_image = snap.init_image;
      if (snap.mask_image) body.mask_image = snap.mask_image;
      if (snap.mode && snap.mode !== 'txt2img') {
        body.denoise = snap.denoise ?? 0.72;
        body.grow_mask_by = snap.grow_mask_by ?? 6;
      }
      if (Array.isArray(snap.loras) && snap.loras.length) body.loras = snap.loras;
      if (snap.lora_context) body.lora_context = snap.lora_context;
      if (snap.seed != null && snap.seed !== '') body.seed = snap.seed;
      if (snap.workflow_values) body.workflow_values = snap.workflow_values;

      const commitCompletedImage = (first, toastMessage = '图片生成完成') => {
        if (!first?.url) throw new Error('生成完成但未返回图片地址');
        const filename = first.name || extractFilenameFromUrl(first.url);
        const provider = first.provider || currentProvider;
        const imageName = filename || `koma_${Math.floor(Date.now() / 1000)}.png`;
        const imageItem = {
          id: `${provider}:${filename || Date.now()}`,
          provider,
          name: imageName,
          url: first.url,
          thumbUrl: filename ? resolveGalleryThumbUrl({ provider, name: filename }, currentProvider, edgeConfig) : first.url,
          previewUrl: filename ? resolveGalleryPreviewUrl({ provider, name: filename }, currentProvider, edgeConfig) : first.url,
          prompt: snap.prompt,
          basePrompt: snap.basePrompt || snap.prompt,
          neg: snap.negative_prompt,
          size: `${snap.width}x${snap.height}`,
          steps: snap.steps,
          seed: first.seed != null ? String(first.seed) : snap.seed,
          wf: snap.wf,
          artist: snap.artist,
          parent_id: snap.parent_id,
          operation: snap.operation || snap.mode || 'txt2img',
          upscale: snap.upscale,
          favorite: false,
          project: '',
          tags: [],
          t: Number(first.t) || Date.now(),
        };

        setLatestImage(imageItem);
        setSessionHistory((prev) => mergeSingleResultIntoHistory(prev, imageItem, { maxItems: 30 }));
        setJobs((prev) => prev.map((j) => (j.id === nextJob.id ? { ...j, status: 'done', result: imageItem, progress: { phase: '已完成', percent: 100 } } : j)));

        // Persist metadata to shared gallery library & optional background auto-sync to JSimages/R2
        if (filename) {
          StudioApi.saveGalleryRecord({
            provider,
            name: filename,
            prompt: imageItem.prompt,
            basePrompt: imageItem.basePrompt,
            neg: imageItem.neg,
            size: imageItem.size,
            steps: imageItem.steps,
            seed: imageItem.seed === '' ? undefined : imageItem.seed,
            wf: imageItem.wf || undefined,
            artist: imageItem.artist || undefined,
            parent_id: imageItem.parent_id,
            operation: imageItem.operation,
            upscale: imageItem.upscale,
            t: imageItem.t,
          })
            .then(async saved => {
              await refreshGallery();
              if (saved.item?.cloud_url) addToast('已自动推送到云端图库 (JSimages)', 'good');
              if (saved.item?.cloud_sync_failed) addToast('云端同步失败，可从图库重新推送', 'bad');
            })
            .catch(() => {});
        }
        addToast(toastMessage, 'good');
      };

      try {
        const res = await generateWithProgress(body, {
          signal: controller.signal,
          onProgress: (pkt) => {
            setJobs((prev) => prev.map((j) => (j.id === nextJob.id ? { ...j, progress: pkt } : j)));
          },
        });
        commitCompletedImage(res?.data?.[0]);
      } catch (err) {
        let cancelled = controller.signal.aborted || err?.name === 'AbortError';
        let failureMessage = err?.message || '生成失败';

        if (!cancelled && err?.jobId) {
          // Gateway already accepted this job before the SSE stream dropped:
          // wait for its outcome via `/api/recent-results` instead of losing the image or resubmitting.
          setJobs((prev) =>
            prev.map((j) =>
              j.id === nextJob.id
                ? {
                    ...j,
                    progress: {
                      phase: '连接中断，正在等待 GPU 返回结果…',
                      transport: 'reconnecting',
                      current: null,
                      total: null,
                      percent: null,
                    },
                  }
                : j,
            ),
          );
          let found = null;
          try {
            found = await recentControllerRef.current.waitForJob(err.jobId, controller.signal);
          } catch (waitErr) {
            if (controller.signal.aborted || waitErr?.name === 'AbortError') {
              cancelled = true;
            }
          }
          if (!cancelled && found && found.status === 'complete') {
            commitCompletedImage(
              {
                url: found.url,
                provider: found.provider,
                name: found.name,
                seed: found.seed ?? snap.seed ?? null,
                t: Number(found.t) || Date.now(),
              },
              '断线重连成功，已找回生成图片',
            );
            return;
          }
          if (!cancelled && found) {
            if (found.status === 'error') {
              failureMessage = found.message || '生成失败';
            } else if (found.status === 'deleted') {
              failureMessage = '这张图已从图库删除';
            }
          }
        }

        setJobs((prev) =>
          prev.map((j) =>
            j.id === nextJob.id
              ? { ...j, status: cancelled ? 'cancelled' : 'failed', error: cancelled ? '已取消' : failureMessage }
              : j,
          ),
        );
        if (!cancelled) addToast('生成失败：' + failureMessage, 'bad');
      } finally {
        abortMapRef.current.delete(nextJob.id);
        runningRef.current = false;
      }
    };

    void run();
  }, [durableQueue, jobs, currentProvider, edgeConfig, refreshGallery, addToast]);

  const activeJob = jobs.find((j) => j.status === 'running') || null;
  const queuedCount = jobs.filter((j) => j.status === 'queued').length;

  const handleCancelJob = async (id) => {
    if (durableQueue) {
      try {
        await StudioApi.cancelQueueJob(id);
        await refreshServerQueue();
        addToast('已取消队列任务');
      } catch (err) {
        addToast('取消失败：' + err.message, 'bad');
      }
      return;
    }
    abortMapRef.current.get(id)?.abort('user-cancel');
  };

  const handleRemovePendingJob = async (id) => {
    if (durableQueue) {
      try {
        await StudioApi.deleteQueueJob(id);
        await refreshServerQueue();
      } catch (err) {
        addToast('移除失败：' + err.message, 'bad');
      }
      return;
    }
    setJobs((prev) => prev.filter((j) => j.id !== id));
  };

  const handleRetryQueueJob = async (job) => {
    if (durableQueue && job?.id) {
      try {
        await StudioApi.retryQueueJob(job.id);
        await refreshServerQueue();
        addToast('已重新入队', 'good');
      } catch (err) {
        addToast('重跑失败：' + err.message, 'bad');
      }
      return;
    }
    void enqueueSnapshots([job.snapshot]).catch(err => addToast(err.message, 'bad'));
  };

  const handleClearFinishedJobs = async () => {
    if (durableQueue) {
      try {
        await StudioApi.clearQueueFinished();
        await refreshServerQueue();
        addToast('已清理已完成队列记录');
      } catch (err) {
        addToast('清理失败：' + err.message, 'bad');
      }
      return;
    }
    setJobs((prev) => prev.filter((j) => ['running', 'queued'].includes(j.status)));
  };

  const handleChangeQueueConcurrency = async (nextConc) => {
    try {
      const res = await StudioApi.saveQueueSettings(nextConc);
      const saved = Number(res.concurrency || nextConc);
      setQueueConcurrency(saved);
      if (res.max_concurrency) setQueueMaxConcurrency(Number(res.max_concurrency));
      addToast(saved === 2 ? '已保存双路并发设置' : '已保存单路队列设置', 'good');
    } catch (err) {
      addToast('并发设置保存失败：' + err.message, 'bad');
    }
  };

  const handleSendImageToEdit = useCallback(async (item, targetMode = 'img2img') => {
    if (!item?.url) return;
    if (isVideoMedia(item)) { addToast('请先抽取视频关键帧，再送入图生图', 'bad'); return; }
    try {
      const resp = await fetch(item.url, { credentials: 'same-origin' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ''));
        reader.onerror = () => reject(new Error('读取图片失败'));
        reader.readAsDataURL(blob);
      });
      setInitImage(dataUrl);
      setEditParent(item.provider + ':' + item.name);
      setMaskImage('');
      const [w, h] = String(item.size || '').split('x').map(Number);
      const { prompt, artistId } = resolveArtistReuse(item, artistEntries);
      if (prompt) selectArtist(artistId);
      setForm((prev) => ({
        ...prev,
        mode: targetMode,
        denoise: targetMode === 'inpaint' ? 0.85 : 0.72,
        prompt: prompt || prev.prompt,
        negative_prompt: item.neg ?? prev.negative_prompt,
        width: Number.isFinite(w) && w >= 256 ? w : prev.width,
        height: Number.isFinite(h) && h >= 256 ? h : prev.height,
      }));
      setTab('draw');
      setCreationMode('image');
      if (targetMode === 'inpaint') setMaskOpen(true);
      addToast(targetMode === 'inpaint' ? '已载入参考图，请涂抹需要局部重绘的区域' : '已载入参考图进入图生图模式', 'good');
    } catch (err) {
      addToast('加载原图失败：' + err.message, 'bad');
    }
  }, [addToast, artistEntries, selectArtist]);

  const handleReuseMetadata = (item) => {
    if (item?.job_type === 'video' || item?.job_type === 'seedvr2' || isVideoMedia(item)) {
      const reused = reuseVideoSettings(item);
      setMediaIntent({ item: reused, kind: reused.job_type === 'seedvr2' ? 'seedvr2' : 'video', token: Date.now() });
      setCreationMode(item.job_type === 'seedvr2' ? 'seedvr2' : 'video');
      setTab('draw');
      return;
    }
    const [w, h] = String(item.size || '').split('x').map(Number);
    const { prompt, artistId } = resolveArtistReuse(item, artistEntries);
    setForm((prev) => ({
      ...prev,
      prompt: prompt || prev.prompt,
      negative_prompt: item.neg ?? item.negative_prompt ?? prev.negative_prompt,
      width: Number.isFinite(w) && w >= 256 ? w : (item.width || prev.width),
      height: Number.isFinite(h) && h >= 256 ? h : (item.height || prev.height),
      steps: item.steps || prev.steps,
      cfg_scale: item.cfg_scale ?? prev.cfg_scale,
      lora_strength: item.lora_strength ?? prev.lora_strength,
      seed: String(item.seed ?? ''),
      upscale: Boolean(item.upscale),
    }));
    selectArtist(artistId);
    setTab('draw');
    addToast('已将参数载入创作台', 'good');
    setCreationMode('image');
  };

  const openReproduction = (item) => {
    const snapshot = findWorkSnapshot(item, jobs);
    if (item.job_type === 'video' || item.job_type === 'seedvr2' || isVideoMedia(item) || item.operation === 'seedvr2') {
      if (snapshot?.job_type === 'seedvr2') handleReuseMetadata(snapshot);
      else if (item.operation === 'seedvr2' && !item.job_type) handleSendToMedia(item, 'seedvr2');
      else handleReuseMetadata(item);
      return;
    }
    setReproduction({
      source: reproductionSource(item, snapshot, artistEntries), workflow: workflowState,
      slots: workflowSlots, temporary: Boolean(loraDraft), external: Boolean(externalImage),
      selected: mediaNodeId, nodes: poolNodes, poolKnown, status, provider: currentProvider,
      demo: Boolean(globalThis.KOMA_DEMO_MODE),
    });
  };

  const applyReproduction = (source, slots, node) => {
    setForm({ ...DEFAULT_FORM, ...source.form });
    setInitImage(source.initImage);
    setMaskImage(source.maskImage);
    setEditParent(source.parentId);
    setLoraDraft(null);
    setWorkflowSlots(slots);
    setCharacterCard(null);
    setUndoPrompt(null);
    selectArtist(source.artistId);
    if (node !== mediaNodeId) selectMediaNode(node);
    setRoutes(previous => ({ ...previous, image: false }));
    setReproduction(null);
    setCreationMode('image');
    setTab('draw');
    addToast('复现参数已载入草稿，尚未提交任务', 'good');
  };

  const handleToggleFavorite = async (item) => {
    if (!item.name) return;
    const nextFav = !item.favorite;
    setGalleryItems((prev) => prev.map((g) => (g.name === item.name && g.provider === item.provider ? { ...g, favorite: nextFav } : g)));
    if (lightboxItem?.name === item.name) setLightboxItem((prev) => ({ ...prev, favorite: nextFav }));
    try {
      await StudioApi.saveGalleryRecord({ provider: item.provider || currentProvider, name: item.name, favorite: nextFav });
    } catch (err) {
      addToast('收藏更新失败：' + err.message, 'bad');
    }
  };

  const handleUpdateGalleryMetadata = useCallback(async (item, patch) => {
    if (!item?.name) return;
    const provider = item.provider || currentProvider;
    setGalleryItems((prev) =>
      prev.map((g) =>
        g.name === item.name && (g.provider || currentProvider) === provider
          ? { ...g, ...patch }
          : g,
      ),
    );
    setLightboxItem((prev) =>
      prev && prev.name === item.name && (prev.provider || currentProvider) === provider
        ? { ...prev, ...patch }
        : prev,
    );
    try {
      await StudioApi.saveGalleryRecord({ provider, name: item.name, ...patch });
      if ('project' in patch) void refreshProjects();
      addToast('作品信息已保存', 'good');
    } catch (err) {
      addToast('保存作品信息失败：' + err.message, 'bad');
      void refreshGallery();
    }
  }, [currentProvider, refreshProjects, refreshGallery, addToast]);

  const handleDeleteGalleryItems = async (targets, { deleteCloud = false } = {}) => {
    if (!targets?.length) return;
    const payloadItems = targets.map((item) => ({
      provider: item.provider || currentProvider,
      name: item.name,
    }));
    try {
      await StudioApi.batchGallery({
        action: 'delete',
        items: payloadItems,
        delete_cloud: Boolean(deleteCloud),
      });
    } catch {
      for (const item of targets) {
        try {
          await StudioApi.deleteGalleryItem(item, currentProvider, edgeConfig);
        } catch (err) {
          addToast(`删除 ${item.name} 失败：${err.message}`, 'bad');
        }
      }
      if (deleteCloud) {
        const urls = targets.map((t) => t.cloud_url).filter(Boolean);
        if (urls.length) {
          await StudioApi.deleteFromCloudGallery(urls).catch(() => {});
        }
      }
    }
    for (const item of targets) {
      const id = galleryRecordIdentity({ ...item, provider: item.provider || currentProvider });
      if (id) deletedGalleryIdsRef.current.add(id);
      const name = extractRecentFilename(item);
      if (name) deletedGalleryIdsRef.current.add(name);
    }
    setSessionHistory((prev) =>
      prev.filter((h) => !targets.some((t) => extractRecentFilename(t) && extractRecentFilename(t) === extractRecentFilename(h))),
    );
    setLightboxItem((prev) => {
      if (!prev?.name) return prev;
      const deleted = targets.some(
        (t) => t.name === prev.name && (t.provider || currentProvider) === (prev.provider || currentProvider),
      );
      return deleted ? null : prev;
    });
    await refreshGallery();
    addToast(deleteCloud ? `已永久删除 ${targets.length} 张作品（含云端副本）` : `已永久删除 ${targets.length} 张作品`);
  };

  const handleCreateProject = useCallback(async (name) => {
    await StudioApi.createProject(name);
    await refreshProjects();
    addToast(`已新建项目文件夹「${name}」`, 'good');
  }, [refreshProjects, addToast]);

  const handleRenameProject = useCallback(async (oldName, newName) => {
    await StudioApi.renameProject(oldName, newName);
    await refreshGallery();
    addToast(`项目已重命名为「${newName}」`, 'good');
  }, [refreshGallery, addToast]);

  const handleDeleteProject = useCallback(async (name) => {
    try {
      await StudioApi.deleteProject(name);
      await refreshGallery();
      addToast(`已删除项目文件夹「${name}」，原作品已移至未分类`);
    } catch (err) {
      addToast('删除项目失败：' + err.message, 'bad');
    }
  }, [refreshGallery, addToast]);

  const handleBatchMove = useCallback(async (targets, project) => {
    if (!targets?.length) return;
    try {
      const payloadItems = targets.map((t) => ({ provider: t.provider || currentProvider, name: t.name }));
      await StudioApi.batchGallery({ action: 'move', items: payloadItems, project: project || '' });
      await refreshGallery();
      addToast(
        project
          ? `已将 ${targets.length} 张作品移入项目「${project}」`
          : `已将 ${targets.length} 张作品移至「未分类」`,
        'good',
      );
    } catch (err) {
      addToast('批量移入项目失败：' + err.message, 'bad');
    }
  }, [currentProvider, refreshGallery, addToast]);

  const handleBatchTag = useCallback(async (targets, tags) => {
    if (!targets?.length || !tags?.length) return;
    try {
      const payloadItems = targets.map((t) => ({ provider: t.provider || currentProvider, name: t.name }));
      await StudioApi.batchGallery({ action: 'tag', items: payloadItems, tags });
      await refreshGallery();
      addToast(`已为 ${targets.length} 张作品添加标签（${tags.join('、')}）`, 'good');
    } catch (err) {
      addToast('批量打标失败：' + err.message, 'bad');
    }
  }, [currentProvider, refreshGallery, addToast]);

  const handleBatchFavorite = useCallback(async (targets, favorite = true) => {
    if (!targets?.length) return;
    try {
      const payloadItems = targets.map((t) => ({ provider: t.provider || currentProvider, name: t.name }));
      await StudioApi.batchGallery({ action: 'favorite', items: payloadItems, favorite: Boolean(favorite) });
      await refreshGallery();
      addToast(favorite ? `已批量收藏 ${targets.length} 张作品` : `已取消 ${targets.length} 张作品的收藏`, 'good');
    } catch (err) {
      addToast('批量收藏更新失败：' + err.message, 'bad');
    }
  }, [currentProvider, refreshGallery, addToast]);

  const handleBatchZip = useCallback(async (targets) => {
    if (!targets?.length) return;
    try {
      const payloadItems = targets.map((t) => ({ provider: t.provider || currentProvider, name: t.name }));
      const blob = await StudioApi.batchGalleryZip(payloadItems);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'koma-gallery-export.zip';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2500);
      addToast(`已打包导出 ${targets.length} 张作品（原图 + JSON）`, 'good');
    } catch (err) {
      addToast('ZIP 打包导出失败：' + err.message, 'bad');
    }
  }, [currentProvider, addToast]);

  const handleBatchCloudPush = useCallback(async (targets) => {
    if (!targets?.length) return;
    try {
      const payloadItems = targets.map((t) => ({ provider: t.provider || currentProvider, name: t.name }));
      const res = await StudioApi.batchGallery({ action: 'cloud_push', items: payloadItems });
      await refreshGallery();
      const okCount = res?.succeeded ?? res?.pushed ?? res?.updated ?? targets.length;
      const failCount = res?.failed ?? 0;
      if (failCount > 0) {
        addToast(`云端推送完成：成功 ${okCount} 张，失败 ${failCount} 张`, 'bad');
      } else {
        addToast(`已推送 ${okCount} 张作品到云端图库 (JSimages)`, 'good');
      }
    } catch (err) {
      addToast('批量推送云端失败：' + err.message, 'bad');
    }
  }, [currentProvider, refreshGallery, addToast]);

  const handlePushItemToCloud = useCallback(async (item) => {
    if (!item?.name) return;
    if (!cloudConfigRef.current?.enabled) {
      addToast('请先启用并配置云端图库 (JSimages)', 'bad');
      setCloudModalOpen(true);
      return;
    }
    const provider = item.provider || currentProvider;
    try {
      const res = await StudioApi.pushToCloudGallery({ provider, name: item.name });
      const patch = {
        ...(res?.item || {}),
        cloud_url: res?.url || res?.item?.cloud_url || '',
        cloud_provider: res?.item?.cloud_provider || cloudConfigRef.current?.provider || 'jsimages',
        cloud_synced_at: res?.item?.cloud_synced_at || Date.now(),
      };
      setGalleryItems((prev) =>
        prev.map((g) => (g.name === item.name && (g.provider || currentProvider) === provider ? { ...g, ...patch } : g)),
      );
      setLightboxItem((prev) =>
        prev && prev.name === item.name && (prev.provider || currentProvider) === provider ? { ...prev, ...patch } : prev,
      );
      addToast('已推送到云端图库 (JSimages)', 'good');
      void refreshGallery();
    } catch (err) {
      addToast('推送云端失败：' + err.message, 'bad');
    }
  }, [currentProvider, refreshGallery, addToast]);

  const handleDeleteCloudCopy = useCallback(async (item) => {
    if (!item?.cloud_url) return;
    try {
      await StudioApi.deleteFromCloudGallery([item.cloud_url]);
      const provider = item.provider || currentProvider;
      await StudioApi.saveGalleryRecord({
        provider,
        name: item.name,
        cloud_url: '',
        cloud_provider: '',
        cloud_synced_at: null,
      }).catch(() => {});
      const cleared = { cloud_url: '', cloud_provider: '', cloud_synced_at: null };
      setGalleryItems((prev) =>
        prev.map((g) => (g.name === item.name && (g.provider || currentProvider) === provider ? { ...g, ...cleared } : g)),
      );
      setLightboxItem((prev) =>
        prev && prev.name === item.name && (prev.provider || currentProvider) === provider ? { ...prev, ...cleared } : prev,
      );
      addToast('已清理云端图库副本', 'good');
    } catch (err) {
      addToast('清理云端副本失败：' + err.message, 'bad');
    }
  }, [currentProvider, addToast]);

  const handleImportGalleryFiles = useCallback(async (files, project = '') => {
    if (!files?.length) return [];
    let okCount = 0;
    const imported = [];
    const errors = [];
    for (const file of files) {
      try {
        const response = await StudioApi.importGalleryMedia(file, { project: project || undefined });
        imported.push(...(response.items || (response.item ? [response.item] : [])).map(hydrateGalleryItem));
        okCount += 1;
      } catch (err) {
        errors.push(`${file.name || '作品'}：${err.message}`);
      }
    }
    if (okCount > 0) {
      await refreshGallery();
      addToast(
        project
          ? `已导入 ${okCount} 份作品到项目「${project}」`
          : `已导入 ${okCount} 份作品到图库`,
        'good',
      );
    }
    if (errors.length) {
      addToast(`部分作品导入失败：${errors[0]}`, 'bad');
    }
    return imported;
  }, [refreshGallery, addToast, hydrateGalleryItem]);

  const handleSaveArtistEntries = async (nextEntries, nextSelectedId) => {
    const res = await StudioApi.saveArtistLibrary(nextEntries, artistRevision);
    setArtistEntries(res.entries || nextEntries);
    setArtistRevision(res.revision ?? artistRevision + 1);
    selectArtist(nextSelectedId);
  };

  const handlePowerAction = async (action, options = {}) => {
    try {
      const res = await StudioApi.setPower(action, options);
      addToast(
        res?.msg || (action === 'on' ? '已发送开机请求' : action === 'cancel-queue' ? '正在撤销 Kaggle 排队…' : action === 'confirm-off' ? '已完成关机状态检测' : '已保存停止请求，等待平台核实'),
        res?.confirmed === false && action === 'confirm-off' ? 'info' : 'good',
      );
      await refreshStatus();
    } catch (err) {
      addToast(err.message, 'bad');
    }
  };

  async function handleApplyCharacter(card) {
    setCharacterCard({ ...card, token: Date.now() });
    if (creationMode === 'image') {
      const reference = card.reference_images?.[0];
      const item = galleryItems.find(entry => entry.provider === reference?.provider && entry.name === reference?.name);
      if (item) await handleSendImageToEdit(item);
      setForm(previous => ({
        ...previous,
        prompt: appendTagDedup(previous.prompt, card.prompt),
        negative_prompt: appendTagDedup(previous.negative_prompt, card.negative_prompt),
      }));
      const slots = (card.loras || []).map(lora => ({
        lora_name: lora.name,
        strength_model: lora.strength ?? 1,
        strength_clip: lora.strength ?? 1,
        enabled: true,
        character_card_id: card.id,
      }));
      setLoraSlots(previous => [...previous.filter(slot => !slot.character_card_id), ...slots]);
    }
    addToast(`已挂载角色卡「${card.name}」`, 'good');
  }

  const phase = status?.phase || 'checking';
  const phaseShort = (typeof window !== 'undefined' && window.KomaRuntimeStatus?.phaseLabel)
    ? window.KomaRuntimeStatus.phaseLabel(status || {}, edgeConfig)
    : ({ ready: '就绪', off: '已关机', booting: '开机中', deploying: '部署中', stopping: '停止中', error: '异常' }[phase] || '检查中');
  const direct = ['local', 'amd', 'modelscope'].includes(currentProvider) && status?.runtime_managed === false;
  const initialView = useRef(false);
  useEffect(() => {
    if (initialView.current || phase === 'checking') return;
    if (direct) {
      if (phase !== 'ready') return;
      if (status.llm_ready && !status.comfy_ready) setCreationMode('chat');
    } else {
      if (!engineSetup && !isCloudflare) return;
      if (tab === 'draw' && phase === 'off' && engineSetup?.editable && !engineSetup.force_url
        && !engineSetup[currentProvider]?.configured && !poolNodes.length) setTab('engine');
    }
    initialView.current = true;
  }, [direct, currentProvider, engineSetup, isCloudflare, phase, status, poolNodes.length, tab]);
  const onlinePoolNodes = useMemo(() => poolNodes.filter(n => n.enabled !== false && n.health?.online), [poolNodes]);

  const primaryDownloadNode = useMemo(() => ({
    is_primary: true,
    id: 'primary',
    name: `主节点 · ${providerLabels[currentProvider] || currentProvider}`,
    provider: currentProvider,
  }), [currentProvider]);

  const refreshBgDownloads = useCallback(async (silent = true) => {
    if (globalThis.KOMA_DEMO_MODE) return;
    const targets = [];
    if (status?.phase === 'ready') {
      targets.push({ id: 'primary', name: primaryDownloadNode.name, provider: currentProvider });
    }
    for (const node of onlinePoolNodes) {
      if (node.id && node.id !== 'primary') {
        targets.push({ id: node.id, name: node.name || node.id, provider: node.provider || '' });
      }
    }
    if (!targets.length) {
      setBgDownloads([]);
      return;
    }
    if (!silent) setBgDownloadsLoading(true);
    try {
      const results = await Promise.all(
        targets.map(async (target) => {
          try {
            const res = await StudioApi.listNodeDownloads(target.id);
            const items = Array.isArray(res?.items) ? res.items : [];
            return items.map(item => ({
              ...item,
              _nodeId: target.id,
              _nodeName: target.name,
              _nodeProvider: target.provider,
            }));
          } catch {
            return [];
          }
        }),
      );
      const merged = results.flat().sort((a, b) => {
        const aActive = a.status === 'downloading' || a.status === 'queued' ? 1 : 0;
        const bActive = b.status === 'downloading' || b.status === 'queued' ? 1 : 0;
        if (bActive !== aActive) return bActive - aActive;
        return Number(b.updated_at || b.created_at || 0) - Number(a.updated_at || a.created_at || 0);
      });
      if (!downloadsHydratedRef.current) {
        downloadsHydratedRef.current = true;
        for (const item of merged) {
          if (item.status === 'done') seenDoneDownloadIdsRef.current.add(`${item._nodeId}:${item.id}`);
        }
      } else {
        for (const item of merged) {
          const key = `${item._nodeId}:${item.id}`;
          if (item.status === 'done' && !seenDoneDownloadIdsRef.current.has(key)) {
            seenDoneDownloadIdsRef.current.add(key);
            addToast(`模型「${item.basename || item.filename}」后台下载完成`, 'good');
          }
        }
      }
      setBgDownloads(merged);
    } finally {
      if (!silent) setBgDownloadsLoading(false);
    }
  }, [status?.phase, primaryDownloadNode.name, currentProvider, onlinePoolNodes, addToast]);

  const activeBgDownloads = useMemo(
    () => bgDownloads.filter(t => t.status === 'queued' || t.status === 'downloading'),
    [bgDownloads],
  );

  useEffect(() => {
    if (globalThis.KOMA_DEMO_MODE) return undefined;
    if (status?.phase !== 'ready' && onlinePoolNodes.length === 0) return undefined;
    void refreshBgDownloads(true);
    const intervalMs = activeBgDownloads.length > 0 ? 2500 : (tab === 'queue' || tab === 'templates' ? 8000 : 20000);
    const timer = setInterval(() => {
      if (!document.hidden) void refreshBgDownloads(true);
    }, intervalMs);
    return () => clearInterval(timer);
  }, [status?.phase, onlinePoolNodes.length, activeBgDownloads.length, tab, refreshBgDownloads]);

  const handleCancelBgDownload = useCallback(async (task) => {
    try {
      await StudioApi.cancelNodeDownload(task.id, task._nodeId || 'primary');
      addToast(`已取消下载「${task.basename || task.filename}」`);
      void refreshBgDownloads(true);
    } catch (err) {
      addToast('取消下载失败：' + (err?.message || '未知错误'), 'bad');
    }
  }, [addToast, refreshBgDownloads]);

  const mediaSelectableNodes = useMemo(() => poolNodes.filter(n => n.enabled !== false && ((n.capabilities || []).includes('image') || (n.capabilities || []).includes('video'))), [poolNodes]);
  const llmSelectableNodes = useMemo(() => poolNodes.filter(n => n.enabled !== false && (n.capabilities || []).includes('llm')), [poolNodes]);

  return (
    <div className="ms-shell">
      {externalOpen && <ExternalSettings config={external} error={externalError} onClose={() => setExternalOpen(false)} onSave={(kind, item) => {
        setExternal(previous => ({ ...previous, [kind]: item }));
        setRoutes(previous => ({ ...previous, [kind]: false }));
        addToast(item ? '已保存，请在创作页选择外部服务' : '已移除外部服务', 'good');
      }}/>}
      <StudioNavigation
        tab={tab} onNavigate={setTab} currentProvider={currentProvider}
        phase={phase} phaseShort={phaseShort} status={status} onlineNodes={onlinePoolNodes}
        queueCount={jobs.filter(job => job.status === 'running').length + queuedCount + activeBgDownloads.length}
      />
      <main className="ms-main">
        {tab === 'draw' && (
          <CreationToolbar
            mode={creationMode} onMode={setCreationMode} external={external} routes={routes}
            onRoute={(mode, enabled) => setRoutes(previous => ({ ...previous, [mode]: enabled }))}
            onOpenExternal={() => setExternalOpen(true)} externalCount={externalCount}
            onDeployModel={isCloudflare || globalThis.KOMA_DEMO_MODE ? undefined : setDeployTarget}
            nodes={creationMode === 'chat' ? llmSelectableNodes : mediaSelectableNodes}
            selectedNode={creationMode === 'chat' ? llmNodeId : mediaNodeId}
            onSelectNode={creationMode === 'chat' ? selectLlmNode : selectMediaNode}
            currentProvider={currentProvider} phase={phase}
          >
            {creationMode !== 'chat' && !routes[creationMode] && (
              <CharacterCards galleryItems={galleryItems} onToast={addToast} onApply={handleApplyCharacter} />
            )}
          </CreationToolbar>
        )}
        {tab === 'draw' && creationMode === 'chat' && <div className={externalChat ? 'ms-external-chat' : ''}>
          {externalChat && <p className="ms-alert info">本次对话的历史和附件会发送至 {externalChat.base_url} · {externalChat.model}</p>}
          <ChatPage external={externalChat} llmNodeId={llmNodeId} status={status} deployedModel={deployedChatModel} setDeployedModel={setDeployedChatModel}
            llmNodes={poolKnown ? llmSelectableNodes : undefined} onToast={addToast} onImage={text=>{const values=creativePrompt(text);setForm(previous=>({...previous,...values}));setCreationMode('image');}} onStoryboard={text=>{setBatchSource(text);setBatchOpen(true);}} onVideo={text=>{setMediaIntent({...creativePrompt(text),token:Date.now()});setCreationMode('video');}}/>
        </div>}
        <ExternalImages visible={tab === 'draw' && creationMode === 'image' && Boolean(externalImage)} config={external?.image}
          form={form} setForm={setForm} onCount={setExternalCount} onCloud={() => setCloudModalOpen(true)} cloud={cloudGalleryConfig}
          onOpen={item => setLightboxItem(hydrateGalleryItem(item))} onSaved={item => {
            const image = hydrateGalleryItem(item);
            setLatestImage(image);
            setSessionHistory(previous => mergeSingleResultIntoHistory(previous, image, { maxItems: 30 }));
            void refreshGallery();
          }}/>
        {tab === 'draw' && ['video','seedvr2'].includes(creationMode) && <VideoPage intent={mediaIntent} characterCard={characterCard} initialKind={creationMode} galleryItems={galleryItems} workflowState={workflowState} mediaNodeId={mediaNodeId} status={status} durable={durableQueue} onSubmit={handleSubmitMedia} onImportFiles={handleImportGalleryFiles} onOpenLightbox={openMediaPreview} onGoTab={setTab} onToast={addToast}/>}
        {tab === 'draw' && creationMode === 'image' && !externalImage && (
          <DrawPage
            form={form}
            setForm={setForm}
            initImage={initImage}
            setInitImage={value=>{setInitImage(value);setEditParent(null);}}
            maskImage={maskImage}
            setMaskImage={setMaskImage}
            loraSlots={loraSlots}
            setLoraSlots={setLoraSlots}
            nodeId={mediaNodeId}
            nodeName={mediaSelectableNodes.find(node => node.id === mediaNodeId)?.name || (mediaNodeId && mediaNodeId !== 'primary' ? mediaNodeId : '主引擎')}
            onWorkflowAdded={name => setWorkflowState(previous => ({
              ...previous, names: [...new Set([...previous.names, name])],
            }))}
            onUseLoraWorkflow={slot => {
              setLoraDraft(slot ? { wf: slot.civitai.wf, hash: slot.civitai.workflow_hash, slots: [slot] } : null);
              addToast(slot ? `已将「${slot.civitai.name}」加入本次「${slot.civitai.wf || '内置 MOSS'}」工作流` : '已恢复原工作流与槽位', 'good');
            }}
            profileId={profileId}
            onSelectProfile={handleSelectProfile}
            tier={tier}
            setTier={setTier}
            artistEntries={artistEntries}
            selectedArtistId={selectedArtistId}
            onSelectArtist={selectArtist}
            workflowState={drawWorkflow}
            activeJob={activeJob}
            queueCount={queuedCount}
            latestImage={isVideoMedia(latestImage) ? null : latestImage}
            sessionHistory={sessionHistory.filter(item=>!isVideoMedia(item))}
            status={status}
            onSubmitGenerate={handleSubmitGenerate}
            onCancelActive={() => activeJob && handleCancelJob(activeJob.id)}
            onOpenLayout={() => setLayoutOpen(true)}
            onOpenBatch={() => setBatchOpen(true)}
            onOpenPrompts={() => setPromptsOpen(true)}
            onOpenArtists={() => setArtistsOpen(true)}
            onOpenMaskEditor={() => setMaskOpen(true)}
            onOpenLightbox={setLightboxItem}
            onSendImageToEdit={handleSendImageToEdit}
            onGoTab={setTab}
            onToast={addToast}
          />
        )}

        {tab === 'queue' && (
          <QueuePage
            jobs={jobs}
            durable={durableQueue}
            concurrency={queueConcurrency}
            maxConcurrency={queueMaxConcurrency}
            onChangeConcurrency={handleChangeQueueConcurrency}
            onCancelJob={handleCancelJob}
            onRemovePending={handleRemovePendingJob}
            onRetryJob={handleRetryQueueJob}
            onReuseSnapshot={handleReuseMetadata}
            onClearFinished={handleClearFinishedJobs}
            onOpenLightbox={openMediaPreview}
            downloads={bgDownloads}
            downloadsLoading={bgDownloadsLoading}
            nodeReady={status?.phase === 'ready' || onlinePoolNodes.length > 0}
            onRefreshDownloads={() => void refreshBgDownloads(false)}
            onCancelDownload={handleCancelBgDownload}
            onOpenDownloadModal={() => setDownloadNode(
              status?.phase === 'ready'
                ? primaryDownloadNode
                : (onlinePoolNodes[0] || primaryDownloadNode),
            )}
            onOpenTemplates={() => setTab('templates')}
          />
        )}

        {tab === 'workflows' && (
          <WorkflowsPage
            workflowState={workflowState}
            onRefreshWorkflows={refreshWorkflows}
            isCloudflare={isCloudflare}
            onToast={addToast}
          />
        )}

        {tab === 'gallery' && (
          <GalleryPage
            items={galleryItems}
            projects={galleryProjects}
            cloudConfig={cloudGalleryConfig}
            loading={galleryLoading}
            onRefresh={refreshGallery}
            onToggleFavorite={handleToggleFavorite}
            onDeleteItems={handleDeleteGalleryItems}
            onReuseItem={openReproduction}
            onOpenLightbox={setLightboxItem}
            onCreateProject={handleCreateProject}
            onRenameProject={handleRenameProject}
            onDeleteProject={handleDeleteProject}
            onBatchMove={handleBatchMove}
            onBatchTag={handleBatchTag}
            onBatchFavorite={handleBatchFavorite}
            onBatchZip={handleBatchZip}
            onBatchCloudPush={handleBatchCloudPush}
            onImportFiles={handleImportGalleryFiles}
            onOpenCloudConfig={() => setCloudModalOpen(true)}
            onToast={addToast}
          />
        )}

        {tab === 'probe' && (
          <ProbePage
            status={status}
            deployment={edgeConfig.deployment}
            onToast={addToast}
            onOpenDownload={(node) => setDownloadNode(node)}
            onOpenDrive={(nodesList) => setDriveModalNodes(Array.isArray(nodesList) ? nodesList : [])}
            onOpenTemplates={(node) => {
              setTemplateHardwareNode(node || null);
              setTab('templates');
            }}
            onGoEngine={(node) => {
              if (node && ['modelscope', 'amd'].includes(node.provider)) {
                setNotebookEntry({ provider: node.provider });
              } else {
                setNotebookEntry(null);
              }
              setTab('engine');
            }}
          />
        )}

        {tab === 'templates' && (
          <TemplatesPage
            status={status}
            hardwareNode={templateHardwareNode}
            poolNodes={poolNodes}
            bgDownloads={bgDownloads}
            onToast={addToast}
            onOpenDownload={(node) => {
              void refreshBgDownloads(true);
              setDownloadNode(node || primaryDownloadNode);
            }}
            onOpenQueue={() => setTab('queue')}
            onOpenImageDraw={async (imageTemplate) => {
              const spec = buildImageTemplateWorkflow(imageTemplate);
              if (spec) {
                setForm(prev => ({ ...prev, steps: spec.steps, cfg_scale: spec.cfg_scale }));
                try {
                  if (spec.builtin) {
                    await StudioApi.useBuiltinWorkflow();
                  } else if (spec.workflow) {
                    await StudioApi.saveWorkflow({
                      name: spec.name,
                      workflow: spec.workflow,
                      overwrite: true,
                      auto_install: false,
                    });
                    await StudioApi.useWorkflow(spec.name);
                  }
                  await refreshWorkflows();
                  addToast(`已自动切换为「${imageTemplate.title.split('·')[0].trim()}」工作流（${spec.steps} 步 / CFG ${spec.cfg_scale}）`, 'good');
                } catch (err) {
                  addToast(`工作流已准备，可在「工作流」页确认启用：${err?.message || ''}`, 'warn');
                }
              }
              setCreationMode('image');
              setTab('draw');
            }}
            onOpenVideoTemplate={settings => {
              setMediaIntent({ settings, kind: 'video', token: Date.now() });
              setCreationMode('video');
              setTab('draw');
            }}
            onGoEngine={deployment => {
              if (deployment) setNotebookEntry(deployment);
              setTab('engine');
            }}
            onApplyTemplateToEngine={(tpl) => {
              setPrefillLlmTemplate({ ...tpl, _token: Date.now() });
              setTab('engine');
              addToast(`已将「${tpl.model || tpl.id}」填入模型设置`, 'good');
            }}
          />
        )}

        {(tab === 'settings' || tab === 'engine') && (
          <SettingsCenter
            key={tab}
            channels={tab === 'engine'}
            onNavigate={setTab}
            onConsumeTemplate={() => setPrefillLlmTemplate(null)}
            onOpenCloudConfig={() => setCloudModalOpen(true)}
            cloudConfig={cloudGalleryConfig}
            durable={durableQueue}
            concurrency={queueConcurrency}
            maxConcurrency={queueMaxConcurrency}
            onChangeConcurrency={handleChangeQueueConcurrency}
            onDeployModel={isCloudflare || globalThis.KOMA_DEMO_MODE ? undefined : setDeployTarget}
            onExternalSettings={() => setExternalOpen(true)}
            onCreate={(mode, nodeId = '') => {
              setRoutes(previous => ({ ...previous, [mode]: false }));
              if (mode === 'chat') selectLlmNode(nodeId);
              else selectMediaNode(nodeId);
              setCreationMode(mode);
              setTab('draw');
              void refreshStatus();
            }}
            notebookEntry={notebookEntry}
            onCloseNotebook={() => setNotebookEntry(null)}
            onSelectNotebook={setNotebookEntry}
            onSelectChannel={handleSelectChannel}
            onOpenProbe={() => setTab('probe')}
            onOpenDownload={(node) => setDownloadNode(node)}
            onOpenDrive={() => setDriveModalNodes([])}
            onOpenTemplates={() => setTab('templates')}
            prefillLlmTemplate={prefillLlmTemplate}
            status={status}
            powerData={powerData}
            edgeConfig={edgeConfig}
            engineSetup={engineSetup}
            jobs={jobs}
            onGallery={() => { void refreshGallery(); setTab('gallery'); }}
            onSample={!drawWorkflow.active && !selectedArtistId && !initImage && !maskImage
              && Object.entries(DEFAULT_FORM).every(([key, value]) => form[key] === value)
              ? () => setForm({ ...DEFAULT_FORM, width: 512, height: 512,
                  prompt: 'a traveller in a red coat, misty mountains at sunrise, cinematic light, illustration' })
              : undefined}
            switchingProvider={switchingProvider}
            onSwitchProvider={handleSwitchProvider}
            onSaveEngineSetup={handleSaveEngineSetup}
            onRefreshEngine={async () => {
              await Promise.all([refreshStatus(), refreshEngineSetup()]);
            }}
            onPowerAction={handlePowerAction}
            onSavePolicy={async (nextPolicy) => {
              const saved = await StudioApi.savePowerSettings(nextPolicy);
              setPowerData(saved);
              return saved;
            }}
            onToast={addToast}
          />
        )}
      </main>

      {/* Global Floating Task & Background Download Dock */}
      {((activeJob && tab !== 'queue') || (activeBgDownloads.length > 0 && !downloadNode && tab !== 'queue')) && (
        <div className="ms-float-stack">
          {activeBgDownloads.length > 0 && !downloadNode && tab !== 'queue' && (() => {
            const top = activeBgDownloads[0];
            const pctVal = Number.isFinite(Number(top.percent)) ? Number(top.percent) : 0;
            const dlGb = Number(top.downloaded_bytes || 0) / (1024 ** 3);
            const totalGb = Number(top.total_bytes || 0) / (1024 ** 3);
            const speedMb = Number(top.speed_bps || 0) / (1024 ** 2);
            return (
              <div className="ms-float-dock ms-float-dock-dl">
                <div className="ms-row" style={{ justifyContent: 'space-between', gap: 6 }}>
                  <strong style={{ fontSize: '0.82rem', display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
                    <Loader2 size={13} className="ms-spin" style={{ color: 'var(--ms-signal)', flexShrink: 0 }} />
                    <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={top.basename || top.filename}>
                      {top.phase === 'verifying' ? '校验中' : top.status === 'queued' ? '排队下载' : '后台下载'} · {top.basename || top.filename}
                    </span>
                  </strong>
                  <div className="ms-row" style={{ gap: 4, flexShrink: 0 }}>
                    {activeBgDownloads.length > 1 && <span className="ms-tag ms-mono">+{activeBgDownloads.length - 1}</span>}
                    <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={() => setTab('queue')}>
                      <Download size={12} /> 查看
                    </button>
                    <button type="button" className="ms-btn ms-btn-danger ms-btn-sm" aria-label="取消下载" onClick={() => void handleCancelBgDownload(top)}>
                      <Square size={11} />
                    </button>
                  </div>
                </div>
                <div className="ms-progress-bar">
                  <div className="ms-progress-fill" style={{ width: `${Math.max(4, Math.min(100, pctVal))}%` }} />
                </div>
                <div className="ms-row ms-mono" style={{ justifyContent: 'space-between', fontSize: '0.73rem', color: 'var(--ms-ink-2)' }}>
                  <span>
                    {totalGb > 0 ? `${dlGb.toFixed(2)} / ${totalGb.toFixed(2)} GB (${pctVal.toFixed(1)}%)` : `${dlGb.toFixed(2)} GB`}
                  </span>
                  <span>{speedMb > 0.05 ? `${speedMb.toFixed(1)} MB/s` : (top._nodeName || '')}</span>
                </div>
              </div>
            );
          })()}

          {activeJob && tab !== 'queue' && (
            <div className="ms-float-dock">
              <div className="ms-row" style={{ justifyContent: 'space-between' }}>
                <strong style={{ fontSize: '0.84rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                  <span className="ms-dot booting" />
                  {activeJob.progress?.total
                    ? `采样 ${activeJob.progress.current ?? 0}/${activeJob.progress.total}`
                    : activeJob.progress?.phase || '生成中…'}
                </strong>
                <div className="ms-row">
                  {queuedCount > 0 && <span className="ms-tag ms-mono">+{queuedCount} 排队</span>}
                  <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={() => setTab('queue')}>
                    队列 <ChevronRight size={13} />
                  </button>
                  <button type="button" className="ms-btn ms-btn-danger ms-btn-sm" aria-label="取消任务" onClick={() => handleCancelJob(activeJob.id)}>
                    <Square size={11} />
                  </button>
                </div>
              </div>
              <div className="ms-progress-bar">
                <div className="ms-progress-fill" style={{ width: `${Math.max(8, activeJob.progress?.percent ?? 14)}%` }} />
              </div>
            </div>
          )}
        </div>
      )}

      {/* Creative Modals */}
      <MossLayoutModal
        open={layoutOpen}
        width={form.width}
        height={form.height}
        currentPrompt={form.prompt}
        currentNegative={form.negative_prompt}
        onClose={() => setLayoutOpen(false)}
        onToast={addToast}
        onApply={({ compiledPrompt, width, height, cleanedNegative, removedNegTokens }) => {
          setForm((prev) => ({
            ...prev,
            prompt: compiledPrompt,
            width,
            height,
            negative_prompt: cleanedNegative !== null ? cleanedNegative : prev.negative_prompt,
          }));
          addToast(
            removedNegTokens.length
              ? `坐标排版已写入，并自动清理冲突负向词（${removedNegTokens.length} 项）`
              : '坐标排版 JSON 已写入正向提示词',
            'good',
          );
        }}
      />

      <BatchParserModal
        open={batchOpen}
        initialText={batchSource}
        defaults={{
          width: form.width,
          height: form.height,
          steps: form.steps,
          cfg_scale: form.cfg_scale,
          lora_strength: form.lora_strength,
          upscale: form.upscale,
        }}
        onClose={() => setBatchOpen(false)}
        onEnqueueBatch={async (items) => {
          let referenceImage = '', referenceParent = '';
          const reference = characterCard?.reference_images?.[0];
          if (reference) {
            const item = galleryItems.find(entry => entry.provider === reference.provider && entry.name === reference.name);
            if (!item?.url || isVideoMedia(item)) throw new Error('角色卡参考图不可用，请重新挂载角色卡');
            try {
              const response = await fetch(item.url, { credentials: 'same-origin' });
              if (!response.ok) throw new Error('HTTP ' + response.status);
              const blob = await response.blob();
              referenceImage = await new Promise((resolve, reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result || '')); reader.onerror = () => reject(new Error('读取参考图失败')); reader.readAsDataURL(blob); });
              referenceParent = reference.provider + ':' + reference.name;
            } catch (failure) { throw new Error('载入分镜角色参考图失败：' + failure.message); }
          }
          const artist = artistEntries.find((a) => a.id === selectedArtistId) || null;
          const snapshots = items.map((it) => ({
            title: it.title,
            prompt: applyArtistPrompt(appendTagDedup(it.prompt, characterCard?.prompt || ''), artist),
            basePrompt: it.prompt,
            negative_prompt: appendTagDedup(it.negative_prompt || form.negative_prompt, characterCard?.negative_prompt || ''),
            width: it.width,
            height: it.height,
            steps: it.steps,
            cfg_scale: it.cfg_scale,
            lora_strength: it.lora_strength,
            seed: it.seed || '',
            upscale: Boolean(it.upscale),
            artist: artist ? { id: artist.id, name: artist.name, prompt: artist.prompt } : null,
            wf: drawWorkflow.active || null,
            loras: buildStoryboardLoraPayload(loraSlots, characterCard),
            ...(mediaNodeId ? { route_requirements: { node_id: mediaNodeId, mode: 'image' } } : {}),
            ...(referenceImage ? { mode: 'img2img', init_image: referenceImage, denoise: Number(form.denoise ?? 0.72), parent_id: referenceParent, operation: 'img2img' } : { operation: 'txt2img' }),
          }));
          await enqueueSnapshots(snapshots, loraSlots, drawWorkflow.draft);
          setTab('queue');
        }}
      />

      <PromptLibraryDrawer
        open={promptsOpen}
        onClose={() => setPromptsOpen(false)}
        canUndo={Boolean(undoPrompt)}
        onUndo={() => {
          if (!undoPrompt) return;
          setForm((prev) => ({ ...prev, prompt: undoPrompt.prompt, negative_prompt: undoPrompt.negative_prompt }));
          setUndoPrompt(null);
          addToast('已撤销上次词条插入');
        }}
        onInsertPositive={(tag) => {
          setUndoPrompt({ prompt: form.prompt, negative_prompt: form.negative_prompt });
          setForm((prev) => ({ ...prev, prompt: appendTagDedup(prev.prompt, tag) }));
          addToast('已插入正向词条');
        }}
        onInsertNegative={(tag) => {
          setUndoPrompt({ prompt: form.prompt, negative_prompt: form.negative_prompt });
          setForm((prev) => ({ ...prev, negative_prompt: appendTagDedup(prev.negative_prompt, tag) }));
          addToast('已插入负向词条');
        }}
        onApplyStyle={(entry) => {
          setUndoPrompt({ prompt: form.prompt, negative_prompt: form.negative_prompt });
          const next = applyStyleTemplate(form.prompt, form.negative_prompt, entry);
          setForm((prev) => ({ ...prev, prompt: next.prompt, negative_prompt: next.negative_prompt }));
          addToast(`已应用风格模板「${entry.name}」`, 'good');
        }}
      />

      <ArtistLibraryModal
        open={artistsOpen}
        entries={artistEntries}
        selectedId={selectedArtistId}
        syncNote={artistSyncNote}
        onClose={() => setArtistsOpen(false)}
        onSelect={selectArtist}
        onSaveEntries={handleSaveArtistEntries}
        onToast={addToast}
      />

      {reproduction && <ReproductionModal
        request={reproduction}
        onClose={() => setReproduction(null)}
        onApply={applyReproduction}
      />}

      <LightboxModal
        item={lightboxItem}
        onSelectItem={openMediaPreview}
        projects={galleryProjects}
        cloudConfig={cloudGalleryConfig}
        onClose={() => setLightboxItem(null)}
        onReuse={openReproduction}
        onSendToEdit={handleSendImageToEdit}
        onSendToVideo={item=>handleSendToMedia(item,'video')}
        onSeedVR2={item=>handleSendToMedia(item,'seedvr2')}
        onExtractFrames={handleExtractVideoFrame}
        onToggleFavorite={handleToggleFavorite}
        onUpdateMetadata={handleUpdateGalleryMetadata}
        onPushToCloud={handlePushItemToCloud}
        onDeleteCloudCopy={handleDeleteCloudCopy}
        onOpenCloudConfig={() => setCloudModalOpen(true)}
        onDelete={(item, opts) => handleDeleteGalleryItems([item], opts)}
        onToast={addToast}
      />

      <CloudGalleryModal
        open={cloudModalOpen}
        config={cloudGalleryConfig}
        onClose={() => setCloudModalOpen(false)}
        onSaved={(saved) => setCloudGalleryConfig(saved)}
        onToast={addToast}
      />

      {deployTarget && <ModelDeployDialog
        initialTarget={deployTarget} nodes={llmSelectableNodes} status={status}
        onClose={() => setDeployTarget(null)}
        onTemplates={() => setTab('templates')}
        onChat={(nodeId, model) => {
          setRoutes(previous => ({ ...previous, chat: false }));
          selectLlmNode(nodeId);
          setDeployedChatModel({ nodeId, model });
          setCreationMode('chat');
          setTab('draw');
          // A pooled node's cached health can still describe the model before the cutover.
          if (nodeId === 'primary') void refreshStatus();
          else void StudioApi.studioAction('nodes', nodeId, 'health').catch(() => null).then(refreshStatus);
        }}
      />}

      <NodeDownloadModal
        projects={isCloudflare || globalThis.KOMA_DEMO_MODE ? [] : galleryProjects}
        open={Boolean(downloadNode)}
        node={downloadNode}
        onClose={() => {
          setDownloadNode(null);
          void refreshBgDownloads(true);
        }}
        onTaskChange={() => void refreshBgDownloads(true)}
        onToast={addToast}
      />

      <DriveModelsModal
        open={driveModalNodes !== null}
        nodes={driveModalNodes || []}
        onClose={() => setDriveModalNodes(null)}
        onDispatched={(targetNode) => {
          setDriveModalNodes(null);
          if (targetNode) setDownloadNode(targetNode);
        }}
        onToast={addToast}
      />

      <MaskEditorModal
        open={maskOpen}
        imageSrc={initImage}
        initialMask={maskImage}
        growMaskBy={form.grow_mask_by ?? 6}
        onGrowMaskChange={(val) => setForm((prev) => ({ ...prev, grow_mask_by: val }))}
        onClose={() => setMaskOpen(false)}
        onApply={(maskDataUrl) => {
          setMaskImage(maskDataUrl);
          addToast('涂鸦蒙版已保存', 'good');
        }}
      />

      {/* Toast Stack */}
      <div className="ms-toasts" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`ms-toast ${t.tone}`}>{t.message}</div>
        ))}
      </div>
    </div>
  );
}
