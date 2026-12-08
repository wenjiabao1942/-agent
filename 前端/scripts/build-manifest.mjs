import { createHash } from 'node:crypto';
import { readFile, readdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const files=[];
async function collect(dir) {
  for (const entry of await readdir(path.join(root,dir),{withFileTypes:true})) {
    const relative=path.posix.join(dir,entry.name);
    if (entry.isDirectory()) await collect(relative); else if (entry.isFile()) files.push(relative);
  }
}
await collect('src'); await collect('public');
files.push('index.html','package.json','package-lock.json','tsconfig.json','vite.config.ts','scripts/build-manifest.mjs');
const hashes={};
for (const name of files.sort()) hashes[name]=createHash('sha256').update(await readFile(path.join(root,name))).digest('hex');
await writeFile(path.join(root,'dist/build-manifest.json'),JSON.stringify({schema_version:1,files:hashes},null,2)+'\n');
console.log('Frontend build fingerprint saved.');
