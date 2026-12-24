import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile, mkdtemp, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { suiteAdapter, edgeProbe, suiteChecks } from '../sdk-suite.mjs';

const manifest=JSON.parse(await readFile(new URL('../manifest.json',import.meta.url)));
const bytes=Buffer.from('export default {};\r\n');
const sha256=createHash('sha256').update(bytes).digest('hex');
const release={sourceSha:'b'.repeat(40),applicationVersion:manifest.version};
const previous={sourceSha:'a'.repeat(40),applicationVersion:'1.1.2'};
const configuration={accountId:'a'.repeat(32),workerName:'ep-test-edge'};
const tags=r=>[`easyproxy-sha:${r.sourceSha}`,`easyproxy-version:${r.applicationVersion}`,'easyproxy-sba:'+'0'.repeat(64)];

test('provider probe only accepts the single raw module and never follows redirects',async()=>{
  const ctx={request:{configuration},signal:new AbortController().signal,secret:()=> 'fixture'};
  const probe=repeat=>edgeProbe(ctx,async(url,options)=>{
    assert.equal(options.redirect,'error');
    if(url.endsWith('/settings')) return Response.json({success:true,result:{tags:tags(previous)}});
    return new Response(('--abc\r\nContent-Disposition: form-data; name="edge.mjs"\r\n\r\n'+bytes+'\r\n--abc--\r\n').repeat(repeat));
  });
  assert.deepEqual((await probe(1)).bytes,bytes);await assert.rejects(probe(2));
});

// Supply an already reviewed local SpringBok checkout, not an npm package or network URL.
test('SDK full and differential paths each enter the suite once; drift or lost ACK blocks publication',
  {skip:!process.env.SPRINGBOK_SDK_PATH},async()=>{
    const {executeApplication}=await import(pathToFileURL(process.env.SPRINGBOK_SDK_PATH));
    for(const mode of ['deploy','full','reuse','drift','lost','lostAfter','unknown']){
      const dir=await mkdtemp(join(tmpdir(),'ep-sdk-'));
      const reuse=!['full','deploy'].includes(mode);
      if(!reuse)await writeFile(join(dir,'module-edge-code'),bytes);
      const request={...release,schemaVersion:3,taskId:'dc-'+'a'.repeat(32),action:'update',repository:'example/app',applicationId:manifest.id,
        configuration,environment:'test',previous,executionPlan:{skip:reuse?['edge-code']:[],observationDigest:reuse?sha256:null,
          artifacts:[{id:'edge-code',sha256,size:bytes.length}],buildKey:sha256,runId:42}};
      let writes=0;const events=[];
      if(mode==='deploy'){request.action='deploy';request.previous=null;}
      const adapter=suiteAdapter(dir,async()=>mode==='deploy' && !writes?{release:null,versionDigest:sha256}:
        ({tags:tags(writes?release:previous),bytes:mode==='drift'?Buffer.from('different'):bytes,versionDigest:sha256}),
        async(_root,ctx,actual,skipped)=>{writes++;assert.equal(skipped,reuse);assert.deepEqual(Buffer.from(actual),bytes);
          if(mode==='unknown') return suiteChecks(ctx,1,{...request,status:'unknown',errorCode:'EASYPROXY_SBA_SYNC_UNKNOWN',
            diagnostics:{failedStep:'sync'}});
          const ids=['suite-published','service-ready',...(mode==='deploy'?[]:['backup-created','data-preserved'])];
          return suiteChecks(ctx,0,{...request,status:'succeeded',checks:[...ids.map(id=>({id,passed:true})),
            {id:'refresh-nodes',passed:true,durationMs:123},{id:'refresh-r2-reconciled',passed:true}]});});
      const result=await executeApplication({manifest,request,adapter,environment:{SBA_BUILD_DIR:dir},checkpoint:async e=>{
        events.push(e.status);if(mode==='lost'||(mode==='lostAfter'&&events.length===2))throw Error('missing ACK');
      }});
      assert.equal(writes,['lost','drift'].includes(mode)?0:1);
      assert.equal(result.status,mode==='drift'?'failed':['unknown','lost','lostAfter'].includes(mode)?'unknown':'succeeded',mode+': '+JSON.stringify(result));
      if(mode==='lostAfter')assert.deepEqual(events,['started','succeeded']);
      if(result.status==='succeeded'){
        assert.deepEqual(events,['started','succeeded']);
        assert.equal(result.checks.find(c=>c.id==='refresh-nodes').durationMs,123);
      }
      else assert.equal(result.diagnostics.retryable,false);
      if(mode==='unknown')assert.equal(result.diagnostics.providerCode,'EASYPROXY_SBA_SYNC_UNKNOWN');
    }
  });
