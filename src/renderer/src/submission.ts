export function submissionFields(size: string | number, enabled: boolean, expression: string, folder: string) {
  const chunk_size = Number(size)
  if (!Number.isSafeInteger(chunk_size) || chunk_size < 1) throw Error('Enter a positive whole chunk size.')
  if (enabled && !expression.trim()) throw Error('Choose scout frames or disable scouts.')
  return {
    chunk_size,
    use_scout_frames: enabled,
    scout_frames: enabled ? expression.trim() : '',
    output_folder: folder,
  }
}
