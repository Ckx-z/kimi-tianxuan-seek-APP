export async function getKnowledge<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, { signal });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === 'string' ? body.detail : `读取失败（${response.status}）`);
  }
  return response.json() as Promise<T>;
}
