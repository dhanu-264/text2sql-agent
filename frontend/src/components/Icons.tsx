import type { SVGProps } from 'react'

type P = SVGProps<SVGSVGElement>
const base = (p: P) => ({ width: 16, height: 16, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 2, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const, 'aria-hidden': true, ...p })

export const CheckIcon = (p: P) => <svg {...base(p)}><path d="M20 6 9 17l-5-5" /></svg>
export const XIcon = (p: P) => <svg {...base(p)}><path d="M18 6 6 18M6 6l12 12" /></svg>
export const MinusIcon = (p: P) => <svg {...base(p)}><path d="M5 12h14" /></svg>
export const CircleIcon = (p: P) => <svg {...base(p)}><circle cx="12" cy="12" r="8" /></svg>
export const SpinnerIcon = (p: P) => <svg {...base({ className: 'animate-spin', ...p })}><path d="M21 12a9 9 0 1 1-6.2-8.55" /></svg>
export const CopyIcon = (p: P) => <svg {...base(p)}><rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15V6a2 2 0 0 1 2-2h9" /></svg>
export const ChevronIcon = (p: P) => <svg {...base(p)}><path d="m6 9 6 6 6-6" /></svg>
export const SunIcon = (p: P) => <svg {...base(p)}><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></svg>
export const MoonIcon = (p: P) => <svg {...base(p)}><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" /></svg>
export const BoltIcon = (p: P) => <svg {...base(p)}><path d="M13 2 4 14h7l-1 8 9-12h-7z" /></svg>
export const RetryIcon = (p: P) => <svg {...base(p)}><path d="M3 12a9 9 0 0 1 15.5-6.2L21 8M21 3v5h-5M21 12a9 9 0 0 1-15.5 6.2L3 16M3 21v-5h5" /></svg>
export const ShieldIcon = (p: P) => <svg {...base(p)}><path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z" /></svg>
export const DownloadIcon = (p: P) => <svg {...base(p)}><path d="M12 3v12M7 10l5 5 5-5M5 21h14" /></svg>
export const StopIcon = (p: P) => <svg {...base(p)}><rect x="6" y="6" width="12" height="12" rx="2" /></svg>
export const SendIcon = (p: P) => <svg {...base(p)}><path d="M22 2 11 13M22 2l-7 20-4-9-9-4z" /></svg>
