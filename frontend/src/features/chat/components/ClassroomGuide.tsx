"use client";

import { useEffect, useId, useRef, useState } from "react";
import type { CSSProperties } from "react";
import styled from "styled-components";
import { Button } from "@/common/components";
import { useI18n } from "@/i18n";

// The classroom guide: the page stays in view under a dim layer, its main parts are left clear, and a short note
// sits beside each. The page marks the parts with data-guide="<part>" (several elements may share a part). The
// guide measures them on every frame while it is open, so the notes follow the page: the discussion pauses as the
// guide opens, and the controls change their labels and widths.
// A note with no free place beside its part goes to the nearest free place, numbered like a badge on the part.
// On a narrow screen, or when some note has no free place at all, every part is numbered instead and the notes
// become a list in a card. That choice depends only on the page, never on what the guide draws, so it cannot stick.
// Shown once on a learner's first visit (the page decides), and again from the "?" button.

type Side = "below" | "above" | "left" | "right" | "inside";
type Spot = { side: Side; align?: "end" };
type Box = { x: number; y: number; w: number; h: number };
type Size = { w: number; h: number };

// Placed in this order, so an earlier part gets the better place; numbered in reading order (`n`).
const PARTS = [
  { part: "end", n: 6, title: "guideEndTitle", body: "guideEnd",
    spots: [{ side: "below", align: "end" }, { side: "left" }, { side: "above", align: "end" }] },
  { part: "controls", n: 2, title: "guideControlsTitle", body: "guideControls",
    spots: [{ side: "below" }, { side: "right" }] },
  { part: "participants", n: 1, title: "guideParticipantsTitle", body: "guideParticipants",
    spots: [{ side: "right" }, { side: "below" }] },
  { part: "input", n: 4, title: "guideInputTitle", body: "guideInput",
    spots: [{ side: "above" }, { side: "above", align: "end" }] },
  { part: "messages", n: 3, title: "guideMessagesTitle", body: "guideMessages",
    spots: [{ side: "right" }, { side: "above" }, { side: "below" }, { side: "inside" }] },
  { part: "panel", n: 5, title: "guidePanelTitle", body: "guidePanel",
    spots: [{ side: "left" }, { side: "inside" }] },
] as const satisfies readonly { part: string; n: number; title: string; body: string; spots: readonly Spot[] }[];

type Part = (typeof PARTS)[number]["part"];
// "apart": no free place beside the part; the note is elsewhere, numbered like a badge on the part.
type Note = { x: number; y: number; side: Side | "apart"; arrow: number };
// A soft hole (the empty message list) is shown clear, but notes may lie on it: there is nothing to hide.
type Hole = { part: Part; box: Box; soft?: true };
// `bar`: where the guide's bar ends below; `barEnd`: where it stops on the right, short of a part in the page's
// own top bar (End discussion), which shows through beside it. Both depend on the page only.
type Layout = {
  holes: Hole[];
  notes: Partial<Record<Part, Note>>;
  listed: Part[];
  bar: number;
  barEnd: number | null;
};

const TOP_BAR = 57; // the page's top bar, which the guide's bar covers

const NARROW = 760; // the page's own stacked layout: no room for notes beside the parts
const MOST_APART = 2; // more notes away from their parts than this, and the list reads better

const PAD = 6; // clear space around a part
const GAP = 12; // between a part and its note: the note's arrow sits in it
const EDGE = 8; // from the screen's edges, and between notes
const ARROW = 14; // a note overlaps its part by at least twice this along its side, so the arrow points at it
const STEP = 8; // how far a note moves at a time while looking for a free place beside its part
const APART_STEP = 16; // the same, for a note that goes anywhere on the screen

const union = (a: Box, b: Box): Box => {
  const x = Math.min(a.x, b.x);
  const y = Math.min(a.y, b.y);
  return { x, y, w: Math.max(a.x + a.w, b.x + b.w) - x, h: Math.max(a.y + a.h, b.y + b.h) - y };
};

const overlaps = (a: Box, b: Box, margin: number) =>
  a.x < b.x + b.w + margin && b.x < a.x + a.w + margin && a.y < b.y + b.h + margin && b.y < a.y + a.h + margin;

const boxOf = (element: Element): Box => {
  const rect = element.getBoundingClientRect();
  return { x: Math.round(rect.x), y: Math.round(rect.y), w: Math.round(rect.width), h: Math.round(rect.height) };
};

// One message stands for the discussion: one fully in view near the middle of the list, preferably one with an
// "understanding changed" note under it. With no message yet, the empty list itself (`soft`).
function messageElement(): { elements: Element[]; soft?: true } {
  const log = document.querySelector('[data-guide="messages"]');
  if (!log) return { elements: [] };
  const area = log.getBoundingClientRect();
  const middle = area.top + area.height / 2;
  const shown = [...log.querySelectorAll('[data-guide="message"]')]
    .map((line) => line.firstElementChild ?? line) // the bubble and its notes, not the whole row
    .filter((element) => {
      const rect = element.getBoundingClientRect();
      return rect.height > 0 && rect.top >= area.top && rect.bottom <= area.bottom;
    });
  if (shown.length === 0) return { elements: [log], soft: true };
  const distance = (element: Element) => {
    const rect = element.getBoundingClientRect();
    return Math.abs(rect.top + rect.height / 2 - middle);
  };
  const nearest = (elements: Element[]) =>
    elements.reduce((best, element) => (distance(element) < distance(best) ? element : best));
  const withNote = shown.filter((element) => element.querySelector("button") && distance(element) < area.height / 4);
  return { elements: [nearest(withNote.length > 0 ? withNote : shown)] };
}

// The clear areas of a part: its visible elements, one area per row.
function holesOf(part: Part): Hole[] {
  const { elements, soft } =
    part === "messages" ? messageElement() : { elements: [...document.querySelectorAll(`[data-guide="${part}"]`)] };
  const rows: Box[] = [];
  for (const box of elements.map(boxOf).filter((b) => b.w > 0 && b.h > 0).sort((a, b) => a.y - b.y || a.x - b.x)) {
    const row = rows.findIndex((r) => box.y < r.y + r.h && r.y < box.y + box.h);
    if (row >= 0) rows[row] = union(rows[row], box);
    else rows.push(box);
  }
  return rows.map((r) => ({
    part,
    box: { x: r.x - PAD, y: r.y - PAD, w: r.w + 2 * PAD, h: r.h + 2 * PAD },
    ...(soft ? { soft } : {}),
  }));
}

// Positions from lo to hi, nearest to `from` first.
function scan(from: number, lo: number, hi: number): number[] {
  if (lo > hi) return [];
  const start = Math.min(Math.max(from, lo), hi);
  const out = [start];
  for (let d = STEP; start - d >= lo || start + d <= hi; d += STEP) {
    if (start + d <= hi) out.push(start + d);
    if (start - d >= lo) out.push(start - d);
  }
  return out;
}

// Where a note of `size` can go on one side of `target`, best first (inside the screen; free or not).
function spotsFor({ side, align }: Spot, target: Box, { w, h }: Size, view: Size): { x: number; y: number }[] {
  if (side === "below" || side === "above") {
    const y = side === "below" ? target.y + target.h + GAP : target.y - GAP - h;
    if (y < EDGE || y + h > view.h - EDGE) return [];
    const lo = Math.max(EDGE, target.x + 2 * ARROW - w);
    const hi = Math.min(view.w - EDGE - w, target.x + target.w - 2 * ARROW);
    return scan(align === "end" ? target.x + target.w - w : target.x, lo, hi).map((x) => ({ x, y }));
  }
  if (side === "left" || side === "right") {
    const x = side === "right" ? target.x + target.w + GAP : target.x - GAP - w;
    if (x < EDGE || x + w > view.w - EDGE) return [];
    const lo = Math.max(EDGE, target.y + 2 * ARROW - h);
    const hi = Math.min(view.h - EDGE - h, target.y + target.h - 2 * ARROW);
    return scan(target.y, lo, hi).map((y) => ({ x, y }));
  }
  if (w > target.w - 2 * EDGE) return [];
  const x = target.x + (target.w - w) / 2;
  const lo = Math.max(EDGE, target.y + EDGE);
  const hi = Math.min(view.h - EDGE - h, target.y + target.h - EDGE - h);
  return scan(lo, lo, hi).map((y) => ({ x, y }));
}

// Where along its side the note's arrow points: the middle of what the note and its part share.
function arrowAt(side: Side, note: Box, target: Box): number {
  if (side === "inside") return 0;
  const along = side === "below" || side === "above";
  const start = along ? note.x : note.y;
  const length = along ? note.w : note.h;
  const from = Math.max(start, along ? target.x : target.y);
  const to = Math.min(start + length, along ? target.x + target.w : target.y + target.h);
  return Math.round(Math.min(Math.max((from + to) / 2 - start, ARROW), length - ARROW));
}

function layOut(view: Size, bar: Box, sizes: Partial<Record<Part, Size>>): Layout {
  const holes = PARTS.flatMap(({ part }) => holesOf(part));
  const taken: Box[] = [bar];
  const inTopBar = holes.filter(({ box }) => box.y + box.h / 2 < TOP_BAR);
  const barEnd = inTopBar.length > 0 ? Math.min(...inTopBar.map(({ box }) => box.x)) - GAP : null;
  const notes: Layout["notes"] = {};
  let apart = 0;
  let crowded = view.w <= NARROW;
  for (const { part, spots } of crowded ? [] : PARTS) {
    const own = holes.filter((hole) => hole.part === part).map((hole) => hole.box);
    const size = sizes[part];
    if (own.length === 0 || !size) continue;
    const target = own.reduce(union);
    // A note beside its part cannot cover it; one placed apart must not either.
    const free = (box: Box, isApart = false) =>
      taken.every((other) => !overlaps(box, other, EDGE)) &&
      holes.every((hole) => (hole.part === part && !isApart) || hole.soft || !overlaps(box, hole.box, 2));
    let note: Note | null = null;
    for (const spot of spots) {
      const at = spotsFor(spot, target, size, view).find(({ x, y }) => free({ x, y, ...size }));
      if (at) {
        note = { ...at, side: spot.side, arrow: arrowAt(spot.side, { ...at, ...size }, target) };
        break;
      }
    }
    // No place beside the part: the free place nearest it, taken now, before later parts fill the screen
    // (End discussion, in the top bar above the panel, has none beside it).
    if (!note) {
      const at = nearestFree(target, size, view, (box) => free(box, true));
      if (!at || ++apart > MOST_APART) {
        crowded = true;
        break;
      }
      note = { ...at, side: "apart", arrow: 0 };
    }
    notes[part] = note;
    taken.push({ x: note.x, y: note.y, ...size });
  }
  if (crowded) {
    const present = PARTS.filter(({ part }) => holes.some((hole) => hole.part === part)).map(({ part }) => part);
    return { holes, notes: {}, listed: present, bar: bar.y + bar.h, barEnd };
  }
  return { holes, notes, listed: [], bar: bar.y + bar.h, barEnd };
}

// The free place nearest the part for a note that cannot be beside it.
function nearestFree(target: Box, size: Size, view: Size, free: (box: Box) => boolean): { x: number; y: number } | null {
  const cx = target.x + target.w / 2 - size.w / 2;
  const cy = target.y + target.h / 2 - size.h / 2;
  let best: { x: number; y: number } | null = null;
  let bestDistance = Infinity;
  for (let y = EDGE; y + size.h <= view.h - EDGE; y += APART_STEP) {
    for (let x = EDGE; x + size.w <= view.w - EDGE; x += APART_STEP) {
      const distance = Math.hypot(x - cx, y - cy);
      if (distance < bestDistance && free({ x, y, ...size })) {
        best = { x, y };
        bestDistance = distance;
      }
    }
  }
  return best;
}

const numberOf = (part: Part) => PARTS.find((p) => p.part === part)?.n ?? 0;

const Dialog = styled.dialog`
  position: fixed;
  inset: 0;
  box-sizing: border-box;
  width: 100%;
  height: 100%;
  max-width: none;
  max-height: none;
  margin: 0;
  padding: 0;
  overflow: hidden;
  overscroll-behavior: contain;
  border: 0;
  background: transparent;
  color: ${({ theme }) => theme.colors.GRAY[900]};

  &::backdrop { background: transparent; } /* the shade below dims the page, all but the clear parts */
`;

// The highlight: a yellow ring with a soft glow around each clear part. The notes are dark, so that a part and the
// note about it never look alike; a note's title has the ring's yellow.
const Shade = styled.svg`
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  .glow { fill: none; stroke: ${({ theme }) => theme.colors.YELLOW[300]}; stroke-opacity: 0.35; stroke-width: 10px; }
  .ring { fill: none; stroke: ${({ theme }) => theme.colors.YELLOW[300]}; stroke-width: 3px; }
`;

// Over the page's own top bar: the title and the button that closes the guide. One line, so that it never grows
// over the parts below it; texts that do not fit are cut short.
const Bar = styled.div`
  position: absolute;
  top: 0;
  right: 0;
  left: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  box-sizing: border-box;
  height: ${TOP_BAR}px;
  padding: 0 24px;
  z-index: 1; /* over the badges */
  background: ${({ theme }) => theme.colors.WHITE};
  box-shadow: 0 2px 12px rgb(0 0 0 / 20%);

  & > div { min-width: 0; }
  h2, p { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  h2 { margin: 0; font-size: 16px; }
  p { margin: 2px 0 0; color: ${({ theme }) => theme.colors.GRAY[500]}; font-size: 13px; }
  footer { display: flex; flex: 0 1 auto; align-items: center; gap: 12px; min-width: 0; margin-left: auto; }
  footer p { margin: 0; }
  footer button { flex: none; }
  @media (max-width: 760px) {
    padding: 0 12px;
    footer p { display: none; } /* the status in the controls says it too */
  }
`;

// The guide's own yellow, so that it is not taken for one of the page's buttons (the chosen speed is slate).
const CloseButton = styled(Button)`
  && {
    padding: 10px 24px;
    background: ${({ theme }) => theme.colors.YELLOW[300]};
    box-shadow: 0 0 0 4px rgb(252 211 77 / 35%);
    color: ${({ theme }) => theme.colors.GRAY[900]};
    font-size: 15px;
    font-weight: 700;
  }
  &&:hover:not(:disabled) { background: ${({ theme }) => theme.colors.YELLOW[400]}; }
  &&:focus-visible { outline: 2px solid ${({ theme }) => theme.colors.GRAY[900]}; outline-offset: 3px; }
`;

// When the notes do not fit beside the parts: all of them in one list, in the middle of the screen below the bar.
const ListArea = styled.div`
  position: absolute;
  right: 0;
  bottom: 0;
  left: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  box-sizing: border-box;
  padding: 12px;
  z-index: 1; /* over the badges */
  pointer-events: none;
`;

const List = styled.ol`
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 12px 24px;
  box-sizing: border-box;
  width: min(600px, 100%);
  max-height: 100%;
  margin: 0;
  padding: 16px;
  overflow-y: auto;
  border-radius: ${({ theme }) => theme.round.md};
  background: ${({ theme }) => theme.colors.WHITE};
  box-shadow: 0 6px 24px rgb(0 0 0 / 28%);
  list-style: none;
  pointer-events: auto;

  li { display: flex; gap: 8px; font-size: 13px; line-height: 1.45; }
  li b { display: block; font-size: 14px; }
`;

const BADGE = 20;

const Marker = styled.span`
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: ${BADGE}px;
  height: ${BADGE}px;
  border-radius: 50%;
  background: ${({ theme }) => theme.colors.YELLOW[300]};
  color: ${({ theme }) => theme.colors.GRAY[900]};
  font-size: 12px;
  font-weight: 700;
`;

// A part's number on its top left corner, when its note is not beside it.
const Badge = styled(Marker)`
  position: absolute;
  box-shadow: 0 0 0 2px ${({ theme }) => theme.colors.SLATE[700]};
  transform: translate(-50%, -50%);
`;

const ARROW_SIZE = 10;

const NoteBox = styled.div<{ $side: Note["side"] | null }>`
  position: absolute;
  top: 0;
  left: 0;
  box-sizing: border-box;
  width: max-content;
  max-width: min(232px, calc(100vw - ${2 * EDGE}px));
  padding: 10px 12px;
  border-radius: ${({ theme }) => theme.round.sm};
  background: ${({ theme }) => theme.colors.SLATE[700]};
  box-shadow: 0 6px 24px rgb(0 0 0 / 35%);
  color: ${({ theme }) => theme.colors.WHITE};
  font-size: 13px;
  line-height: 1.45;
  visibility: ${({ $side }) => ($side ? "visible" : "hidden")};

  b {
    display: flex;
    align-items: center;
    gap: 6px;
    margin-bottom: 2px;
    color: ${({ theme }) => theme.colors.YELLOW[300]};
    font-size: 14px;
  }

  &::before {
    content: "";
    position: absolute;
    display: ${({ $side }) => ($side && $side !== "inside" && $side !== "apart" ? "block" : "none")};
    width: ${ARROW_SIZE}px;
    height: ${ARROW_SIZE}px;
    background: inherit;
    transform: rotate(45deg);
    ${({ $side }) => {
      const half = `-${ARROW_SIZE / 2}px`;
      const along = `calc(var(--arrow, 0px) - ${ARROW_SIZE / 2}px)`;
      if ($side === "below") return `top: ${half}; left: ${along};`;
      if ($side === "above") return `bottom: ${half}; left: ${along};`;
      if ($side === "right") return `left: ${half}; top: ${along};`;
      if ($side === "left") return `right: ${half}; top: ${along};`;
      return "";
    }}
  }
`;

type ClassroomGuideProps = {
  open: boolean;
  /** The discussion was paused for the guide (and goes on when it closes). */
  paused: boolean;
  onClose: (via: "button" | "escape") => void;
};

export function ClassroomGuide({ open, paused, onClose }: ClassroomGuideProps) {
  const { t } = useI18n();
  const titleId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const bar = useRef<HTMLDivElement>(null);
  const noteElements = useRef<Partial<Record<Part, HTMLDivElement | null>>>({});
  const [layout, setLayout] = useState<Layout | null>(null);

  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (open && !element.open) element.showModal();
    else if (!open && element.open) element.close();
  }, [open]);

  // Closed when the page is hidden (Next keeps it in the tree): a modal dialog would block the page shown next.
  useEffect(() => {
    const element = dialog.current;
    return () => {
      if (element?.open) element.close();
    };
  }, []);

  // Measured on every frame while open; a new layout only when something moved.
  useEffect(() => {
    if (!open) return;
    let frame = 0;
    let last = "";
    const tick = () => {
      const sizes: Partial<Record<Part, Size>> = {};
      for (const { part } of PARTS) {
        const element = noteElements.current[part];
        if (element) sizes[part] = { w: element.offsetWidth, h: element.offsetHeight };
      }
      const barBox = bar.current ? boxOf(bar.current) : { x: 0, y: 0, w: 0, h: 0 };
      const view = { w: document.documentElement.clientWidth, h: window.innerHeight };
      const next = layOut(view, barBox, sizes);
      const key = JSON.stringify(next);
      if (key !== last) {
        last = key;
        setLayout(next);
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [open]);

  const shown = open ? layout : null;
  const listed = shown?.listed ?? [];
  // Parts whose note is not beside them carry a number, and so does their note.
  const numbered = [...listed, ...PARTS.filter(({ part }) => shown?.notes[part]?.side === "apart").map(({ part }) => part)];
  return (
    <Dialog
      ref={dialog}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault(); // the page closes it, so that it can resume the discussion
        onClose("escape");
      }}
    >
      <Shade aria-hidden="true">
        <defs>
          <mask id="csl-guide-clear">
            <rect width="100%" height="100%" fill="white" />
            {shown?.holes.map(({ part, box }) => (
              <rect key={`${part}-${box.x}-${box.y}`} x={box.x} y={box.y} width={box.w} height={box.h} rx={10} fill="black" />
            ))}
          </mask>
        </defs>
        <rect width="100%" height="100%" fill="rgb(15 23 42 / 62%)" mask="url(#csl-guide-clear)" />
        {shown?.holes.map(({ part, box }) => (
          <g key={`${part}-${box.x}-${box.y}`}>
            <rect className="glow" x={box.x} y={box.y} width={box.w} height={box.h} rx={10} />
            <rect className="ring" x={box.x} y={box.y} width={box.w} height={box.h} rx={10} />
          </g>
        ))}
      </Shade>
      <Bar
        ref={bar}
        style={shown?.barEnd != null ? { right: "auto", width: shown.barEnd, borderBottomRightRadius: 12 } : undefined}
      >
        <div>
          <h2 id={titleId}>{t("guideTitle")}</h2>
          <p>{t("guideIntro")}</p>
        </div>
        <footer>
          {paused ? <p>{t("guidePausedNote")}</p> : null}
          <CloseButton autoFocus onClick={() => onClose("button")}>
            {t("guideStart")}
          </CloseButton>
        </footer>
      </Bar>
      {listed.length > 0 ? (
        <ListArea style={{ top: shown?.bar ?? 57 }}>
          <List>
            {PARTS.filter(({ part }) => listed.includes(part))
              .sort((a, b) => a.n - b.n)
              .map(({ part, n, title, body }) => (
                <li key={part}>
                  <Marker aria-hidden="true">{n}</Marker>
                  <span>
                    <b>{t(title)}</b>
                    {t(body)}
                  </span>
                </li>
              ))}
          </List>
        </ListArea>
      ) : null}
      {numbered.map((part) => {
        const hole = shown?.holes.find((h) => h.part === part);
        if (!shown || !hole) return null;
        // Fully on screen, and out from under the bar for a part whose top it covers.
        const underBar = shown.barEnd === null || hole.box.x < shown.barEnd;
        const top = Math.max(hole.box.y, (underBar ? shown.bar : 0) + BADGE / 2 + 2);
        return (
          <Badge key={part} aria-hidden="true" style={{ left: hole.box.x, top }}>
            {numberOf(part)}
          </Badge>
        );
      })}
      {PARTS.map(({ part, n, title, body }) => {
        const note = shown?.notes[part];
        return (
          <NoteBox
            key={part}
            ref={(element) => {
              noteElements.current[part] = element;
            }}
            $side={note?.side ?? null}
            aria-hidden={note ? undefined : true}
            style={note ? ({ left: note.x, top: note.y, "--arrow": `${note.arrow}px` } as CSSProperties) : undefined}
          >
            <b>
              {note?.side === "apart" ? <Marker aria-hidden="true">{n}</Marker> : null}
              {t(title)}
            </b>
            {t(body)}
          </NoteBox>
        );
      })}
    </Dialog>
  );
}
