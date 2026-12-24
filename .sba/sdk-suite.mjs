import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const requireOk = ok => { if (!ok) throw new Error('EASYPROXY_SBA_PLAN_REJECTED'); };
const hash = data => createHash('sha256').update(data).digest('hex');
const phases = ['SOURCE','PYTHON','CREDENTIALS','OUTPUT','TOOLS','RUNTIME','IMAGE','SEALER','GENERATION',
  'MIGRATION','PUBLISH','VERIFY','WRITER','D1','GITHUB','EDGE','PAGES','DOMAINS','CANDIDATE','AUDIT',
  'PROMOTION','SYNC','COMMIT','GENERATION_BASELINE','GENERATION_REGISTRY','GENERATION_SOURCE',
  'GENERATION_RUNTIME','GENERATION_CONFIG','GENERATION_COLLECT','GENERATION_READBACK','GENERATION_OUTPUTS',
  'GENERATION_CONVERSION','GENERATION_VALIDATION'];
const writeFailureCodes=phases.map(phase=>`EASYPROXY_SBA_${phase}_UNKNOWN`);

async function readLimited(response, limit) {
  let length=0;
  const chunks=[];
  for await (const chunk of response.body) {
    length+=chunk.length; requireOk(length<=limit); chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

export async function edgeProbe(ctx, transport=fetch) {
  const {accountId,workerName}=ctx.request.configuration;
  requireOk(/^[a-f0-9]{32}$/.test(accountId) && /^[a-z][a-z0-9-]{1,61}[a-z0-9]$/.test(workerName));
  const base=`https://api.cloudflare.com/client/v4/accounts/${accountId}/workers/scripts/${workerName}`;
  const get=path=>transport(base+path,{redirect:'error',signal:AbortSignal.any([ctx.signal,AbortSignal.timeout(20000)]),
    headers:{authorization:`Bearer ${ctx.secret('EASYPROXY_CLOUDFLARE_API_TOKEN')}`}});
  const response=await get('/settings');
  const settings=JSON.parse((await readLimited(response,65536)).toString('utf8'));
  if (response.status===404 && settings.success===false && settings.errors?.length===1 && settings.errors[0].code===10007)
    return {versionDigest:hash('absent'),release:null};
  requireOk(response.status===200 && settings.success===true);
  const tags=settings.result.tags;
  requireOk(Array.isArray(tags) && tags.length===3 && tags.every(t=>typeof t==='string'));
  const blob=await get(''); requireOk(blob.status===200);
  const raw=await readLimited(blob,3*1024*1024+8192);
  const boundary=/^--([a-f0-9]{1,128})\r\n/.exec(raw.subarray(0,134).toString())?.[1];
  const header=`--${boundary}\r\nContent-Disposition: form-data; name="edge.mjs"\r\n\r\n`;
  const tail=`\r\n--${boundary}--\r\n`;
  requireOk(boundary && raw.indexOf(header)===0 && raw.indexOf(`\r\n--${boundary}`)===raw.length-tail.length &&
    raw.subarray(-tail.length).toString()===tail);
  const bytes=raw.subarray(header.length,-tail.length);
  requireOk(bytes.length>0 && bytes.length<=3*1024*1024);
  return {bytes,tags,versionDigest:hash(JSON.stringify([tags.slice().sort(),hash(bytes)]))};
}

async function executeSuite(root, ctx, bytes, reuse) {
  const temp=process.env.RUNNER_TEMP;
  const input=join(temp,'suite-request.json'), output=join(temp,'suite-result.json');
  const {executionPlan,...request}=ctx.request;
  const options={flag:'wx',mode:0o600};
  await writeFile(input,JSON.stringify(request),options);
  await writeFile(join(temp,'edge.approved'),bytes,options);
  const env={...process.env,EP_PREPARED_SHA256:executionPlan.artifacts[0].sha256,EP_REUSE_EDGE:reuse?'1':'0',
    PYTHONDONTWRITEBYTECODE:'1',PYTHONNOUSERSITE:'1',PYTHONUTF8:'1'};
  for (const key of ['SBA_SDK','SBA_BUILD_DIR','SBA_CHECKPOINT_DIR','SBA_INPUT_DIGEST']) delete env[key];
  // The runner owns the entire Linux process group. Do not kill just the
  // bootstrap on abort and leave a grandchild publishing after our exit.
  ctx.signal.throwIfAborted();
  const exit=await new Promise((resolve,reject)=>{
    const child=spawn('python3.12',['-B','-s',join(root,'bootstrap.py'),'--request',input,'--result',output],
      {env,stdio:'ignore'});
    child.once('error',reject);child.once('close',resolve);
  });
  return suiteChecks(ctx,exit,JSON.parse(await readFile(output,'utf8')));
}

export function suiteChecks(ctx,exit,receipt) {
  const {request}=ctx;
  requireOk(['schemaVersion','taskId','action','sourceSha','applicationVersion'].every(k=>receipt[k]===request[k]));
  if(exit===1 && receipt.status==='unknown' && typeof ctx.unconfirmed==='function') {
    const stage=receipt.diagnostics?.failedStep;
    const phase=phases.find(p=>p.toLowerCase().replaceAll('_','-')===stage);
    if(phase && typeof receipt.errorCode==='string' && receipt.errorCode.startsWith(`EASYPROXY_SBA_${phase}_`) &&
      receipt.errorCode.endsWith('_UNKNOWN'))ctx.unconfirmed(`EASYPROXY_SBA_${phase}_UNKNOWN`);
  }
  requireOk(exit===0 && receipt.status==='succeeded' && Array.isArray(receipt.checks) && receipt.checks.every(row=>row.passed===true));
  const expected=['suite-published','service-ready',...(request.action==='update'?['backup-created','data-preserved']:[])];
  const timers=['collect','subscriptions','nodes','audit','r2','misub','live-check'].map(k=>`refresh-${k}`);
  const events=['r2','misub','commit','result'].map(k=>`refresh-${k}-reconciled`);
  const seen=new Set(receipt.checks.map(row=>row.id));
  requireOk(seen.size===receipt.checks.length && expected.every(id=>seen.has(id)));
  return receipt.checks.map(({id,durationMs})=>{
    requireOk(expected.includes(id)||events.includes(id)||timers.includes(id));
    if(timers.includes(id)||durationMs!==undefined) {
      requireOk(Number.isInteger(durationMs)&&durationMs>=0&&durationMs<=3600000);
      return {id,passed:true,durationMs};
    }
    return {id,passed:true};
  });
}

// The Python process exclusively owns the existing R2 permit, including D1 backup,
// audit and promotion. A skipped code module does not skip the release metadata or data.
export function suiteAdapter(root, probe=edgeProbe, execute=executeSuite) {
  let reuse=false, bytes, checks, digest;
  const publish=async ctx=>{
    requireOk(!checks && hash(bytes)===digest && ctx.request.action==='update' &&
      ctx.request.environment==='sba-pilot-1224' && ctx.request.configuration.bucketName==='ep-sba-pilot-1224-store' &&
      ctx.request.previous.sourceSha==='8f63304ebdcbcea6d565b798d750b47f7e585dec');
    checks=await execute(root,ctx,bytes,reuse);
    // Isolated drill only: lose the acknowledgement AFTER the child exited with verified success.
    ctx.unconfirmed('EASYPROXY_SBA_COMMIT_UNKNOWN');
  };
  const observe=async ctx=>{
    const live=await probe(ctx);
    const expected=checks?ctx.request:ctx.request.previous;
    requireOk(expected ? live.tags?.includes(`easyproxy-sha:${expected.sourceSha}`) &&
      live.tags.includes(`easyproxy-version:${expected.applicationVersion}`) : live.release===null);
    if(checks || reuse) requireOk(hash(live.bytes)===digest);
    if(reuse && !checks) bytes=live.bytes;
    return [{key:'target-0',versionDigest:live.versionDigest}];
  };
  const definition={
    writeFailureCodes,
    prepare({module,artifact}) { requireOk(module.id==='edge-code' && artifact?.length);bytes=artifact; },
    validatePlan({request}) {
      const {skip,artifacts}=request.executionPlan;
      requireOk(artifacts.length===1 && artifacts[0].id==='edge-code' && artifacts[0].size<=3*1024*1024);
      digest=artifacts[0].sha256;reuse=skip.includes('edge-code');
      if(reuse) definition.after=[{id:'rebind-and-refresh',probe:observe,run:publish}];
      return true;
    },
    probe:observe,publish,
    verify() {requireOk(checks);return {checks:[...checks,{id:'plan-applied',passed:true},{id:'modules-verified',passed:true}]};}
  };
  return {deploy:definition,update:definition};
}
