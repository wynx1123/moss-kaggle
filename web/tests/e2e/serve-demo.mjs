import http from 'node:http';
import {readFile,stat} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../../demo-dist');
const types={'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8','.png':'image/png','.webp':'image/webp','.svg':'image/svg+xml','.webm':'video/webm'};
const server=http.createServer(async(request,response)=>{
  try {
    const url=new URL(request.url,'http://localhost');
    if(url.pathname==='/__health'){response.writeHead(200,{'content-type':'text/plain'});response.end('koma-offline-demo');return;}
    const filename=path.resolve(root,'.'+decodeURIComponent(url.pathname==='/'?'/index.html':url.pathname));
    if(!filename.startsWith(root+path.sep)){response.writeHead(403);response.end();return;}
    if(!(await stat(filename)).isFile())throw new Error('Not a file');
    response.writeHead(200,{'content-type':types[path.extname(filename)] || 'application/octet-stream','cache-control':'no-store'});
    response.end(await readFile(filename));
  } catch {response.writeHead(404,{'content-type':'text/plain'});response.end('Not found');}
});
server.listen(5189,'127.0.0.1',()=>console.log('Koma demo serving at http://127.0.0.1:5189'));
