import test from 'node:test';
import assert from 'node:assert/strict';
import { buildMediaSnapshot, parseMediaBindings } from './mediaJobs.js';
import { acceptsMediaFile, formatDuration, isVideoMedia, mediaReference } from './mediaUtils.js';
import { resolveGalleryImageUrl, resolveGalleryThumbUrl, resolveGalleryPreviewUrl, extractFilenameFromUrl } from './api.js';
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
