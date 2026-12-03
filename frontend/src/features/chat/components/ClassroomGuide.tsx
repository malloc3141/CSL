"use client";

import { useEffect, useId, useRef } from "react";
import styled from "styled-components";
import { Button } from "@/common/components";
import { useI18n } from "@/i18n";

// The one-screen guide to the classroom: a sketch of the page with numbered parts, and what each part does.
// Shown once on a learner's first visit (the page decides), and again from the "?" button.

const Dialog = styled.dialog`
  box-sizing: border-box;
  width: min(780px, calc(100% - 32px));
  max-height: calc(100dvh - 32px);
  overscroll-behavior: contain;
  padding: 24px;
  border: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
  border-radius: ${({ theme }) => theme.round.md};
  background: ${({ theme }) => theme.colors.WHITE};
  color: ${({ theme }) => theme.colors.GRAY[900]};

  &::backdrop { background: rgb(0 0 0 / 40%); }
  h2 { margin: 0; font-size: 18px; }
  & > p { margin: 6px 0 16px; color: ${({ theme }) => theme.colors.GRAY[500]}; font-size: 14px; }
  footer { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-top: 16px; }
  footer p { margin: 0; color: ${({ theme }) => theme.colors.GRAY[500]}; font-size: 13px; }
`;

const Marker = styled.span`
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: ${({ theme }) => theme.colors.SLATE[600]};
  color: ${({ theme }) => theme.colors.WHITE};
  font-size: 12px;
  font-weight: 700;
`;

// A small drawing of the classroom page: participants | discussion | understanding panel.
const Sketch = styled.div`
  display: grid;
  grid-template-columns: 22% 1fr 26%;
  height: 190px;
  overflow: hidden;
  border: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
  border-radius: ${({ theme }) => theme.round.sm};
  font-size: 12px;
  font-weight: 600;
`;

const Area = styled.div`
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  padding: 8px;
`;

const Label = styled.div`
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  white-space: nowrap;
`;

const Side = styled(Area)`
  background: ${({ theme }) => theme.colors.GRAY[100]};
  border-right: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
`;

const Chip = styled.div<{ $color: string }>`
  height: 16px;
  border-radius: 6px;
  background: ${({ $color }) => $color};
`;

const Main = styled.div`
  display: grid;
  grid-template-rows: auto 1fr auto;
  min-width: 0;
`;

const Bar = styled(Area)`
  flex-direction: row;
  justify-content: space-between;
  border-bottom: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
`;

const EndChip = styled(Label)`
  padding: 1px 6px;
  border: 1px solid ${({ theme }) => theme.colors.ROSE[200]};
  border-radius: 6px;
  background: ${({ theme }) => theme.colors.ROSE[50]};
  color: ${({ theme }) => theme.colors.ROSE[900]};
`;

const Bubble = styled.div<{ $color: string; $width: string }>`
  width: ${({ $width }) => $width};
  height: 14px;
  border-radius: 6px;
  background: ${({ $color }) => $color};
`;

const Input = styled(Area)`
  flex-direction: row;
  margin: 0 8px 8px;
  padding: 6px 8px;
  border: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
  border-radius: 6px;
`;

const Panel = styled(Area)`
  background: #f8f5df;
  border-left: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
`;

const Legend = styled.ol`
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px 24px;
  margin: 16px 0 0;
  padding: 0;
  list-style: none;
  li { display: flex; gap: 8px; font-size: 14px; line-height: 1.5; }
  b { display: block; }
  @media (max-width: 640px) { grid-template-columns: 1fr; }
`;

const PARTS = [
  ["guideParticipantsTitle", "guideParticipants"],
  ["guideControlsTitle", "guideControls"],
  ["guideMessagesTitle", "guideMessages"],
  ["guideInputTitle", "guideInput"],
  ["guidePanelTitle", "guidePanel"],
  ["guideEndTitle", "guideEnd"],
] as const;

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

  const n = (i: number) => <Marker aria-hidden="true">{i}</Marker>;
  return (
    <Dialog
      ref={dialog}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault(); // the page closes it, so that it can resume the discussion
        onClose("escape");
      }}
    >
      <h2 id={titleId}>{t("guideTitle")}</h2>
      <p>{t("guideIntro")}</p>
      <Sketch aria-hidden="true">
        <Side>
          <Label>{n(1)}{t(PARTS[0][0])}</Label>
          <Chip $color="#e7f0fb" />
          <Chip $color="#f1e9fb" />
          <Chip $color="#fff4e8" />
        </Side>
        <Main>
          <Bar>
            <Label>{n(2)}{t(PARTS[1][0])}</Label>
            <EndChip>{n(6)}{t(PARTS[5][0])}</EndChip>
          </Bar>
          <Area>
            <Label>{n(3)}{t(PARTS[2][0])}</Label>
            <Bubble $color="#f1e9fb" $width="70%" />
            <Bubble $color="#fff4e8" $width="55%" />
            <Bubble $color="#e7f0fb" $width="62%" />
          </Area>
          <Input>
            <Label>{n(4)}{t(PARTS[3][0])}</Label>
          </Input>
        </Main>
        <Panel>
          <Label>{n(5)}{t(PARTS[4][0])}</Label>
        </Panel>
      </Sketch>
      <Legend>
        {PARTS.map(([title, body], i) => (
          <li key={title}>
            {n(i + 1)}
            <span>
              <b>{t(title)}</b>
              {t(body)}
            </span>
          </li>
        ))}
      </Legend>
      <footer>
        <p>{paused ? t("guidePausedNote") : null}</p>
        <Button autoFocus onClick={() => onClose("button")}>
          {t("guideStart")}
        </Button>
      </footer>
    </Dialog>
  );
}
