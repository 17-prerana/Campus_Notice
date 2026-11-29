export function removeNotice(items, noticeId) {
  return items.filter((item) => item.id !== noticeId)
}

export function persistHistory(storage, items) {
  storage.setItem('college-notice-history-v1', JSON.stringify(items.slice(0, 12)))
}
