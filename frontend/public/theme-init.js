// Applies the saved/system theme before first paint (no flash). Loaded as a blocking external script so the
// Content-Security-Policy can forbid inline scripts entirely.
try {
  var t = localStorage.getItem('t2s-theme');
  if (t === 'dark' || (!t && window.matchMedia('(prefers-color-scheme: dark)').matches)) {
    document.documentElement.classList.add('dark');
  }
} catch (e) {}
