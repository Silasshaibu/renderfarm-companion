import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, readFile, readdir, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { submissionFields } from '../src/renderer/src/submission.ts'
import { downloadVerified } from '../src/main/delivery.ts'

test('00170 submission preserves five-frame tasks and explicit scout choice', () => {
  assert.deepEqual(submissionFields('5',false,'1','C:/tmp/renders'),{
    chunk_size:5, use_scout_frames:false, scout_frames:'', output_folder:'C:/tmp/renders'
  })
  assert.equal(submissionFields(5,true,'1,84,168','').scout_frames,'1,84,168')
  assert.throws(()=>submissionFields('0',false,'',''))
  assert.throws(()=>submissionFields('5',true,' ',''))
})
test('168 simulated transfers, duplicate, collision, truncated and expired responses',async t=>{
  const folder=await mkdtemp(join(tmpdir(),'job-00170-'))
  t.after(()=>rm(folder,{recursive:true,force:true}))
  const url='https://example.invalid/output'
  const mock=t.mock.method(globalThis,'fetch',async()=>new Response('frame'))
  const dest=join(folder,'0168.exr')
  for(let i=1;i<=168;i++) await downloadVerified(url,join(folder,String(i).padStart(4,'0')+'.exr'))
  await downloadVerified(url,dest)
  mock.mock.mockImplementation(async()=>new Response('conflict'))
  await assert.rejects(downloadVerified(url,dest))
  assert.equal(await readFile(dest,'utf8'),'frame')
  for(const options of [{status:403},{headers:{'content-length':'100'}},{headers:{'content-type':'text/html'}}]){
    mock.mock.mockImplementation(async()=>new Response('x',options))
    await assert.rejects(downloadVerified(url,join(folder,'failed.exr')))
  }
  assert.equal((await readdir(folder)).length,168)
})

