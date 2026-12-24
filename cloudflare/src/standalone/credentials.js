const encoder=new TextEncoder();
const KEY='dependency-credentials:v1',DOMAIN='koma-dependency-credentials:v1';
class CredentialError extends Error{constructor(message,status=400){super(message);this.status=status;}}
async function encryptionKey(env,domain=DOMAIN){if(!env.KOMA_SECRET)throw new Error('配置加密密钥尚未设置');const bytes=await crypto.subtle.digest('SHA-256',encoder.encode(env.KOMA_SECRET+'\0'+domain));return crypto.subtle.importKey('raw',bytes,'AES-GCM',false,['encrypt','decrypt']);}
const encode=bytes=>btoa(String.fromCharCode(...bytes));
const decode=text=>Uint8Array.from(atob(text),c=>c.charCodeAt(0));
export function cleanCredentials(value){
  if(value==null)return {};
  if(typeof value!=='object'||Array.isArray(value)||Object.keys(value).some(x=>!['huggingface','civitai','github'].includes(x)))throw new CredentialError('访问凭据仅支持 huggingface、civitai、github');
  const result={};for(const [name,token]of Object.entries(value)){if(typeof token!=='string'||token.length>4096||/[\r\n\0]/.test(token))throw new CredentialError('访问令牌必须是单行字符串');result[name]=token.trim();}return result;
}
export async function loadCredentials(env){
  const value=await env.KOMA_CONFIG.get(KEY);if(!value)return {};
  try{const packet=JSON.parse(value);if(packet.version!==1)throw new Error();const bytes=await crypto.subtle.decrypt({name:'AES-GCM',iv:decode(packet.iv),additionalData:encoder.encode(DOMAIN)},await encryptionKey(env),decode(packet.ciphertext));return cleanCredentials(JSON.parse(new TextDecoder().decode(bytes)));}catch{throw new Error('下载凭据无法解密，请重新配置访问令牌');}
}
export async function saveCredentials(env,update){
  const next={...await loadCredentials(env),...cleanCredentials(update)};for(const name of Object.keys(next))if(!next[name])delete next[name];
  const iv=crypto.getRandomValues(new Uint8Array(12)),bytes=await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:encoder.encode(DOMAIN)},await encryptionKey(env),encoder.encode(JSON.stringify(next)));
  await env.KOMA_CONFIG.put(KEY,JSON.stringify({version:1,iv:encode(iv),ciphertext:encode(new Uint8Array(bytes))}));
  return {configured:Object.fromEntries(['huggingface','civitai','github'].map(name=>[name,!!next[name]]))};
}
const DEPLOY_KEY='deployment-credentials:v1',DEPLOY_DOMAIN='koma-deployment-credentials:v1';
const DEPLOY_FIELDS=[
  'KOMA_COLAB_OAUTH',
  'KOMA_COLAB_OAUTH_CLIENT',
  'KOMA_COLAB_ACCOUNTS',
  'KOMA_COLAB_ACCELERATOR',
  'KOMA_COLAB_HIGH_RAM',
  'KOMA_COLAB_AUTO_QUEUE',
  'KOMA_COLAB_MIN_VRAM_GB',
  'KOMA_DUAL_PORT',
  'KOMA_KAGGLE_CREDENTIALS',
  'KOMA_KAGGLE_KERNEL',
  'KOMA_MODEL_DATASET',
];
export async function loadDeploymentCredentials(env){
  const value=await env.KOMA_CONFIG.get(DEPLOY_KEY);if(!value)return {};
  try{const packet=JSON.parse(value);if(packet.version!==1)throw new Error();const bytes=await crypto.subtle.decrypt({name:'AES-GCM',iv:decode(packet.iv),additionalData:encoder.encode(DEPLOY_DOMAIN)},await encryptionKey(env,DEPLOY_DOMAIN),decode(packet.ciphertext));return JSON.parse(new TextDecoder().decode(bytes));}catch{throw new Error('部署凭据无法解密，请重新配置');}
}
export async function saveDeploymentCredentials(env,update){
  if(!update||typeof update!=='object'||Array.isArray(update)||Object.keys(update).some(x=>!DEPLOY_FIELDS.includes(x))||JSON.stringify(update).length>131072)throw new CredentialError('部署凭据格式无效');
  for(const value of Object.values(update))if(value!==null&&typeof value!=='string'&&(typeof value!=='object'||Array.isArray(value)))throw new CredentialError('部署凭据应为字符串或 JSON 对象');
  const next={...await loadDeploymentCredentials(env),...update};for(const name of Object.keys(next))if(next[name]===null||next[name]===''&&name!=='KOMA_MODEL_DATASET')delete next[name];
  const iv=crypto.getRandomValues(new Uint8Array(12)),bytes=await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:encoder.encode(DEPLOY_DOMAIN)},await encryptionKey(env,DEPLOY_DOMAIN),encoder.encode(JSON.stringify(next)));
  await env.KOMA_CONFIG.put(DEPLOY_KEY,JSON.stringify({version:1,iv:encode(iv),ciphertext:encode(new Uint8Array(bytes))}));return {configured:Object.fromEntries(DEPLOY_FIELDS.map(name=>[name,!!next[name]]))};
}
