import { createHash, randomUUID } from 'node:crypto'
import { createReadStream, createWriteStream } from 'node:fs'
import { link, unlink, stat, copyFile, constants } from 'node:fs/promises'
import { pipeline } from 'node:stream/promises'

async function digest(file: string) {
  const hash = createHash('sha256')
  for await (const chunk of createReadStream(file)) hash.update(chunk)
  return hash.digest('hex')
}

export async function downloadVerified(url: string, dest: string) {
  if (new URL(url).protocol !== 'https:') throw Error('Expected HTTPS')
  const response = await fetch(url, { signal: AbortSignal.timeout(600000) })
  const type = response.headers.get('content-type') || ''
  if (response.status !== 200 || !response.body || /text\/html|application\/json/i.test(type)) {
    await response.body?.cancel()
    throw Error('Invalid download response')
  }
  const tmp = dest + '.' + randomUUID() + '.part'
  try {
    await pipeline(response.body as unknown as AsyncIterable<Uint8Array>, createWriteStream(tmp, { flags: 'wx' }))
    const size = (await stat(tmp)).size
    const length = response.headers.get('content-length')
    if (!size || (length && !response.headers.has('content-encoding') && size !== Number(length))) throw Error('Incomplete file')
    // Publish only complete files, without replacing another job's output.
    try {
      try {
        await link(tmp, dest)
      } catch (error) {
        // Removable drives and sandboxed Windows directories may prohibit links.
        if (!['EPERM', 'ENOSYS', 'ENOTSUP', 'EXDEV'].includes((error as NodeJS.ErrnoException).code ?? '')) throw error
        await copyFile(tmp, dest, constants.COPYFILE_EXCL)
      }
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== 'EEXIST' || await digest(tmp) !== await digest(dest)) throw err
    }
  } finally {
    await unlink(tmp).catch(() => {})
  }
}
