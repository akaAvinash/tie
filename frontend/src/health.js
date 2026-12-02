export async function serviceStatus(fetchHealth = fetch) {
  try {
    const response = await fetchHealth('/health', { cache: 'no-store' });
    return response.ok && (await response.json()).status === 'ok'
      ? 'Operational'
      : 'Unavailable';
  } catch {
    return 'Unavailable';
  }
}
