# DESIGN.md — Derrick with AI · "Codefolio Dark"

## 1. Visual Theme & Atmosphere
- Dark, quiet, engineering-notebook feel. Near-black canvas (`#0B0E14`), one electric lime accent (`#B5FF5B`), generous breathing room.
- "Evidence over decoration": audited numbers, deterministic CLI gates, flow chains, and labelled metrics carry the page; no stock photos, no gradients behind text, no glassmorphism cards.
- Voice of the visuals matches the brand line: *Coding agents say "done." Make them prove it.* — plain, verifiable, production-first.

## 2. Color Palette & Roles
| Token | Hex | Role |
|---|---|---|
| `--bg` | `#0B0E14` | Page background |
| `--panel` | `#121720` | Cards, code blocks, metric tiles |
| `--panel-2` | `#1C2532` | Raised elements, tag backgrounds (`#212937` for tags) |
| `--line` | `#262E3A` | 1px borders, dividers, header bottom line |
| `--text` | `#F1F5FB` | Primary text, headings |
| `--muted` | `#9BA7B9` | Secondary text, section notes |
| `--dim` | `#748299` | Small uppercase labels, captions |
| `--lime` | `#B5FF5B` | Single accent: eyebrows, section indices, highlighted H1 phrase, primary CTA, focus ring |
| `--lime-ink` | `#122000` | Text on lime buttons |
| `--lime-line` | `#607340` | Outline of secondary lime CTA |

## 3. Typography & Layout
- **Body**: `-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif`, 16px / 1.7, `tabular-nums`.
- **Mono**: `ui-monospace, monospace` for eyebrows, section indices (`01 / ...`), tags, CLI snippets, and live counters.
- **Container**: `width: min(1180px, calc(100% - 64px))`; mobile `calc(100% - 36px)`.
- **Sections**: `padding: 78px 0`; `prefers-reduced-motion: reduce` disables count-up and transitions.
