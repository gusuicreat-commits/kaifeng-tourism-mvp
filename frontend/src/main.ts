if (import.meta.env.VITE_BACKEND === 'v2') {
  void import('./v2/main')
} else {
  void import('./legacy')
}
