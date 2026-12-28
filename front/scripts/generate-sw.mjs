import { readdir, readFile, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import path from "node:path";
const root = path.resolve(process.argv[2] ?? "dist");
async function walk(dir) {
  let output = [];
  for (const f of await readdir(dir, { withFileTypes: true })) {
    const name = path.join(dir, f.name);
    if (f.isDirectory()) output.push(...(await walk(name)));
    else output.push(name);
  }
  return output;
}
const paths = (await walk(root))
  .filter(
    // 只排除根目录的 sw.js 本身；哈希以 sw 结尾的资源（如 RichEditor-xxxrsw.js）仍要缓存。
    (f) =>
      /\.(js|css|woff2|jpg|png|svg|html)$/.test(f) &&
      f !== path.join(root, "sw.js"),
  )
  .map((f) => "/" + path.relative(root, f).split(path.sep).join("/"))
  .filter(
    (p) =>
      !/^\/assets\/(backgrounds|calligraphy|decor)\//.test(p) &&
      !p.endsWith("/brush.woff2"),
  );
const version = createHash("sha256").update(
  await readFile(path.join(root, "index.html")),
);
for (const asset of [...paths].sort()) {
  version.update(await readFile(path.join(root, asset.slice(1))));
}
const hash = version.digest("hex").slice(0, 12);
const source = `const CACHE='gulunote-shell-${hash}';const FILES=${JSON.stringify(paths)};
self.addEventListener('install',event=>event.waitUntil(caches.open(CACHE).then(cache=>cache.addAll(FILES))));
self.addEventListener('activate',event=>event.waitUntil((async()=>{for(const key of await caches.keys())if(key.startsWith('gulunote-shell-')&&key!==CACHE)await caches.delete(key);await self.clients.claim()})()));
self.addEventListener('fetch',event=>{const req=event.request,url=new URL(req.url);if(req.method!=='GET'||url.origin!==self.location.origin||url.pathname.startsWith('/api/'))return;if(req.mode==='navigate'){event.respondWith(fetch(req).catch(()=>caches.open(CACHE).then(cache=>cache.match('/index.html'))));return;}if(url.pathname==='/theme-init.js'||url.pathname.startsWith('/assets/'))event.respondWith(caches.open(CACHE).then(async cache=>{const saved=await cache.match(req);if(saved)return saved;const response=await fetch(req);if(response.ok)await cache.put(req,response.clone());return response;}));});`;
await writeFile(path.join(root, "sw.js"), source);
console.log(`Offline shell: ${paths.length} local resources, build ${hash}`);
