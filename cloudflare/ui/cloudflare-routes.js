/* Install before the studio starts loading its gallery. Paths come from the Worker. */
(function(root){
  'use strict';
  function install(){
    const element=document.getElementById('koma-edge-config');
    if(!element || typeof root.galleryIdentity!=='function') return;
    let config;
    try{config=JSON.parse(element.textContent);}catch{return;}
    const bases={};
    for(const provider of ['kaggle','colab']){
      const base=config.providerBases?.[provider];
      if(typeof base==='string' && base.startsWith('/') && !base.startsWith('//') && !/[?#]/.test(base)) bases[provider]=base.replace(/\/$/,'');
    }
    const originalIdentity=root.galleryIdentity;
    function imageIdentity(it){
      try{
        const url=new URL(it.url||'',document.baseURI);
        if(url.origin!==location.origin) return null;
        for(const [provider,base] of Object.entries(bases)){
          const prefix=base+'/files/';
          if(url.pathname.startsWith(prefix)){
            const name=url.pathname.slice(prefix.length);
            if(name && !name.includes('/')) return provider+':'+decodeURIComponent(name);
          }
        }
      }catch{}
      return null;
    }
    root.galleryIdentity=function(it){
      if(it.id && /^(colab|kaggle):/.test(it.id)) return it.id;
      if(it.provider && it.name) return it.provider+':'+it.name;
      return imageIdentity(it)||originalIdentity(it);
    };
    root.galleryDeleteTarget=function(it){
      const match=/^(colab|kaggle):([^/]+)$/.exec(root.galleryIdentity(it));
      if(!match || !bases[match[1]]) return null;
      if(!it.gallerySaved && imageIdentity(it)!==match[0]) return null;
      return bases[match[1]]+'/api/gallery/'+match[1]+'/'+encodeURIComponent(match[2]);
    };
  }
  root.KomaEdgeRoutes={install};
})(window);
