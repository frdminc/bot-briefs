const http=require("http"),fs=require("fs"),path=require("path");
const root=process.env.ROOT||path.join(__dirname,"..","site");
const types={".html":"text/html; charset=utf-8",".js":"application/javascript",".svg":"image/svg+xml",".ico":"image/vnd.microsoft.icon",".png":"image/png"};
http.createServer((req,res)=>{let p=decodeURI(new URL(req.url,"http://x").pathname);
 if(p==="/"||/^\/[mge](\/|$)/.test(p)) p="/index.html";
 const f=path.join(root,p); if(!f.startsWith(root)||!fs.existsSync(f)||fs.statSync(f).isDirectory()){res.writeHead(404);return res.end();}
 res.writeHead(200,{"content-type":types[path.extname(f)]||"application/octet-stream"}); res.end(fs.readFileSync(f));}).listen(8799);
