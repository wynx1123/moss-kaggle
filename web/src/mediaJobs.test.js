import test from 'node:test';
import assert from 'node:assert/strict';
import { buildMediaSnapshot, parseMediaBindings } from './mediaJobs.js';
import { acceptsMediaFile, formatDuration, isVideoMedia, mediaReference, gallerySourceLabel } from './mediaUtils.js';
import { StudioApi, resolveGalleryImageUrl, resolveGalleryThumbUrl, resolveGalleryPreviewUrl, extractFilenameFromUrl } from './api.js';
import { createDemoFetch } from './demoMock.js';
import { matchingVideoWorkflows, textToVideoDefaults } from './videoConfig.js';
import { filterGalleryItems } from './galleryUtils.js';
import { extractRecentFilename } from './recentResults.js';

const image={provider:'colab',name:'koma_123_aaaaaaaa.png',media_type:'image'};
const image2={provider:'colab',name:'koma_124_bbbbbbbb.png'};
const video={provider:'colab',name:'koma_125_cccccccc.mp4',media_type:'video',poster_name:image.name};
const form={job_type:'video',mode:'ref2v',profile:'minimax-h3',wf:'video-workflow',bindings:'',prompt:'moving camera',negative_prompt:'blur',width:512,height:896,frames:124,fps:24,vae_tiling:true,offload:true,vram_gb:15,overlap_frames:5,tail_frames:5,motion_strength:0.5,steps:20,cfg_scale:3,seed:'18446744073709551615',keyframe_prompts:['transition']};
const context={workflowNames:['video-workflow'],automaticBindings:{prompt:{node_id:'6',input:'text'}}};

test('video snapshots freeze ordered media references and preserve uint64 seeds',()=>{
  const result=buildMediaSnapshot(form,{...context,references:[image]});
  assert.equal(result.job_type,'video');assert.equal(result.mode,'ref2v');
  assert.equal(result.seed,'18446744073709551615');
  assert.deepEqual(result.reference_images,[{provider:'colab',name:image.name}]);
  const storyboard=buildMediaSnapshot({...form,mode:'storyboard'},{...context,references:[image,image2]});
  assert.equal('segment_frames' in storyboard,false);assert.deepEqual(storyboard.keyframe_prompts,['transition']);assert.deepEqual(storyboard.reference_images,[mediaReference(image),mediaReference(image2)]);
  const continuation=buildMediaSnapshot({...form,mode:'continuation',tail_frames:9},{...context,source:video});
  assert.equal(continuation.tail_frames,9);assert.deepEqual(continuation.source_media,mediaReference(video));
  assert.equal(continuation.operation,'continuation');
});

test('media jobs reject invalid modes, unsafe inputs and unbound workflow choices',()=>{
  for(const patch of [{mode:'unknown'},{width:513},{frames:125},{overlap_frames:124},{overlap_frames:-1},{motion_strength:2},{steps:0},{cfg_scale:31},{seed:'18446744073709551616'}]) assert.throws(()=>buildMediaSnapshot({...form,...patch},{...context,references:[image]}));
  assert.throws(()=>buildMediaSnapshot(form,{...context,references:[]}));
  assert.throws(()=>buildMediaSnapshot({...form,mode:'storyboard'},{...context,references:[image]}));
  assert.throws(()=>buildMediaSnapshot({...form,mode:'storyboard'},{...context,references:Array(7).fill(image)}));
  assert.throws(()=>buildMediaSnapshot({...form,mode:'continuation',tail_frames:4},{...context,source:video}));
  assert.throws(()=>buildMediaSnapshot({...form,mode:'continuation'},{...context,source:image}));
  assert.throws(()=>buildMediaSnapshot({...form,wf:'missing'},{...context,references:[image]}));
  assert.throws(()=>mediaReference({...image,name:'../../private.mp4'}));
  assert.throws(()=>mediaReference({...image,provider:'unknown'}));
  assert.deepEqual(parseMediaBindings(''),{});
  assert.deepEqual(parseMediaBindings('{"prompt":{"node_id":"6","input":"text"}}'),{prompt:{node_id:'6',input:'text'}});
  for(const input of ['broken','[]','null','{"prompt":[]}','{"prompt":{"node_id":"6"}}'])assert.throws(()=>parseMediaBindings(input));
});

test('MiniMax H3 text-to-video creates a prompt-only workflow snapshot',()=>{
  const textToVideo={...form,mode:'t2v',profile:'minimax-h3',wf:'minimax-h3-t2v',prompt:'A paper lantern floats across a quiet lake',seed:'1',width:512,height:896,frames:124,fps:24};
  const supportedParameters=['prompt','width','height','frames','fps','steps','seed'];
  const automaticBindings=Object.fromEntries([...supportedParameters,'negative_prompt','cfg_scale'].map((key,index)=>[key,{node_id:String(index+1),input:key}]));
  const options={workflowNames:['minimax-h3-t2v','local'],automaticBindings,supportedParameters};
  const result=buildMediaSnapshot(textToVideo,options);
  assert.equal(result.mode,'t2v');assert.equal(result.operation,'t2v');
  assert.deepEqual(result.reference_images,[]);assert.equal('parent_id' in result,false);
  assert.equal(result.wf,'minimax-h3-t2v');assert.equal(result.seed,'1');
  assert.equal(result.width,512);assert.equal(result.height,896);assert.equal(result.frames,124);
  for(const key of ['negative_prompt','cfg_scale','vae_tiling','offload','vram_gb','loras'])assert.equal(key in result,false);
  assert.deepEqual(Object.keys(result.bindings),supportedParameters);
  assert.deepEqual(buildMediaSnapshot({...textToVideo,bindings:'stale bindings'},options),result);
  const randomSeed=buildMediaSnapshot({...textToVideo,seed:''},options).seed;
  assert.match(randomSeed,/^[0-9]{1,20}$/);assert.ok(BigInt(randomSeed)<=18446744073709551615n);
  assert.equal(buildMediaSnapshot({...textToVideo,seed:'0'},options).seed,'0');
  assert.equal(buildMediaSnapshot({...textToVideo,wf:'local'},options).wf,'local');
  assert.throws(()=>buildMediaSnapshot(textToVideo,{...options,supportedParameters:['prompt']}),/缺少参数绑定/);
  assert.throws(()=>buildMediaSnapshot(textToVideo,{...options,automaticBindings:{}}),/缺少参数绑定/);
  assert.throws(()=>buildMediaSnapshot({...textToVideo,prompt:'  '},options),/提示词/);
  assert.throws(()=>buildMediaSnapshot(textToVideo,{...options,references:[image]}),/参考素材/);
  assert.throws(()=>buildMediaSnapshot(textToVideo,{...options,source:video}),/参考素材/);
  assert.throws(()=>buildMediaSnapshot({...textToVideo,profile:'wan'},options),/仅支持 MiniMax H3/);
  assert.throws(()=>buildMediaSnapshot({...textToVideo,frames:3621},options),/最多支持 3600 帧/);
  assert.throws(()=>buildMediaSnapshot({...textToVideo,steps:0},options),/步数/);
});

test('video capabilities follow the selected node and keep the default route intact', async t=>{
  const calls=[];
  const demoFetch=createDemoFetch();
  t.mock.method(globalThis,'fetch',async (url,options)=>{
    calls.push(url);
    return demoFetch(url,options);
  });
  await StudioApi.getVideoCapabilities();
  const {media_workflows:workflows}=await StudioApi.getVideoCapabilities('amd #1&foo=bar');
  assert.deepEqual(calls,['api/video/capabilities','api/video/capabilities?node_id=amd%20%231%26foo%3Dbar']);
  const [workflow]=matchingVideoWorkflows(workflows,'t2v','minimax-h3');
  const snapshot=buildMediaSnapshot({...form,...textToVideoDefaults(workflow),mode:'t2v',wf:workflow.name},{
    workflowNames:workflows.map(item=>item.name),automaticBindings:workflow.bindings,supportedParameters:workflow.parameters,
  });
  assert.equal(snapshot.mode,'t2v');
  assert.deepEqual(snapshot.reference_images,[]);
  for (const profile of ['wan','ltx-video','minimax-h3']) {
    assert.ok(matchingVideoWorkflows(workflows,'ref2v',profile)[0]?.ready);
  }
});

test('SeedVR2 snapshots normalize image batches and preserve video lineage',()=>{
  const seed={...form,job_type:'seedvr2',scale:2,target_mode:'scale',denoise:0,color_correction:'wavelet',tile_size:512,batch_size:9};
  const one=buildMediaSnapshot(seed,{...context,source:image});assert.equal(one.batch_size,1);assert.equal(one.media_type,'image');assert.equal(one.operation,'seedvr2');
  const many=buildMediaSnapshot({...seed,target_mode:'short-edge',target_short_edge:2048},{...context,source:video});assert.equal(many.batch_size,9);assert.equal(many.target_short_edge,2048);assert.equal('scale' in many,false);
  const fixed=buildMediaSnapshot(seed,{...context,source:image,supportedParameters:['source_media','target_short_edge']});for(const key of ['denoise','color_correction','tile_size','batch_size'])assert.equal(key in fixed,false);assert.equal(fixed.scale,2);
  assert.throws(()=>buildMediaSnapshot({...seed,batch_size:8},{...context,source:video}));
});

test('video gallery URLs use posters for thumbnails and originals for playback',()=>{
  const edge={providerBases:{colab:'/koma-colab'}};
  assert.equal(isVideoMedia(video),true);assert.equal(isVideoMedia(image),false);
  assert.equal(resolveGalleryThumbUrl(video,'colab',edge),'/koma-colab/api/gallery/colab/'+image.name+'/thumbnail');
  assert.equal(resolveGalleryPreviewUrl(video,'colab',edge),resolveGalleryImageUrl(video,'colab',edge));
  assert.equal(resolveGalleryThumbUrl({...video,poster_name:''},'colab',edge),'');
  assert.equal(extractFilenameFromUrl('/files/'+video.name),video.name);
  assert.equal(extractRecentFilename({url:'/files/'+video.name}),video.name);
  assert.deepEqual(filterGalleryItems([image,video],{mediaFilter:'video'}),[video]);
  assert.deepEqual(filterGalleryItems([image,video],{mediaFilter:'image'}),[image]);
  assert.equal(acceptsMediaFile({name:'film.mp4',type:''}),true);assert.equal(acceptsMediaFile({name:'private.txt',type:'text/plain'}),false);
  assert.equal(formatDuration(75.5),'1:15');assert.equal(formatDuration(3605),'1:00:05');
});

test('mounted video gallery preserves the provider poster path and plays the original file', () => {
  const item = { ...video, provider:'kaggle', operation:'t2v', wf:'minimax-h3-t2v', poster_name:'' };
  const suffix = '/api/gallery/kaggle/' + item.name + '/thumbnail';
  for (const prefix of ['', '/koma', '/studio/amd']) {
    const result = { ...item, url:prefix+'/files/'+item.name, preview_url:prefix+suffix.replace('thumbnail','preview') };
    assert.equal(resolveGalleryThumbUrl({...result, poster_url:prefix+suffix}), prefix+suffix);
    assert.equal(resolveGalleryThumbUrl({...result, thumbnail_url:prefix+suffix}), prefix+suffix);
    assert.equal(resolveGalleryPreviewUrl(result), result.url);
  }
  for (const prefix of ['https://other.host', '//other.host', '/\\other.host', '/?foo=', '/#other']) {
    assert.equal(resolveGalleryThumbUrl({...item, poster_url:prefix+suffix}), '');
  }
  assert.equal(gallerySourceLabel(item),'MiniMax H3');
  assert.equal(gallerySourceLabel({...item,provider:'imported'}),'导入');
  assert.equal(gallerySourceLabel(video),'Colab');
  assert.equal(formatDuration(22/24),'0.92 秒');
  assert.equal(formatDuration(null),'—');
});

test('demo queue results use the demo video and poster even without a file URL', t => {
  for (const [key, value] of Object.entries({ KOMA_DEMO_MODE:true, KOMA_DEMO_VIDEO:'blob:sample', KOMA_DEMO_IMAGE:name=>'demo/'+name })) {
    const original = Object.getOwnPropertyDescriptor(globalThis, key);
    t.after(() => { if (original) Object.defineProperty(globalThis, key, original); else delete globalThis[key]; });
    globalThis[key] = value;
  }
  assert.equal(resolveGalleryPreviewUrl(video), 'blob:sample');
  assert.equal(resolveGalleryImageUrl(video), 'blob:sample');
  assert.equal(resolveGalleryThumbUrl(video), 'demo/'+video.poster_name);
});

 test('P1-3 native short-edge binding retains scale for GPU dimension conversion',()=>{
 const result=buildMediaSnapshot({...form,job_type:'seedvr2',scale:2,target_mode:'scale',denoise:0,color_correction:'lab',tile_size:512,batch_size:5},{...context,source:image,supportedParameters:['reference_images','target_short_edge','color_correction','batch_size']});
 assert.equal(result.scale,2);assert.equal(result.color_correction,'lab');assert.equal('denoise' in result,false);
 });

test('P1-4 character LoRA video and SeedVR2 payloads reject unsafe persistent drafts',()=>{
 const lora={lora_name:'moss.safetensors',strength_model:.7,enabled:true};
 for(const draft of [form,{...form,job_type:'seedvr2',scale:2,target_mode:'scale',denoise:0,color_correction:'lab',tile_size:512,batch_size:1}]){
 assert.deepEqual(buildMediaSnapshot({...draft,loras:[lora]},{...context,source:image,references:[image]}).loras,[lora]);
 assert.throws(()=>buildMediaSnapshot({...draft,loras:[{...lora,lora_name:'../secret'}]},{...context,source:image,references:[image]}));
 }
});
