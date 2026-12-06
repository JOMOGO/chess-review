/**
 * The arrow at the start of a `<summary className="disclosure">`: points
 * right while closed and turns down when open. The browser's own marker is
 * hidden by the `disclosure` class (index.css), so there is one arrow; the
 * open state reaches assistive technology through `<details>` itself.
 */
export default function DisclosureArrow({ open }: { open: boolean }) {
  return (
    <span
      aria-hidden
      className="inline-block w-3 mr-1.5 text-center text-[1.3em] leading-none transition-transform motion-reduce:transition-none"
      style={{ transform: open ? 'rotate(90deg)' : undefined, color: 'var(--text-muted)' }}
    >
      {/* U+25B8, a text glyph: U+25B6 (▶) is drawn as a coloured emoji
          in the window's font. */}
      ▸
    </span>
  )
}
