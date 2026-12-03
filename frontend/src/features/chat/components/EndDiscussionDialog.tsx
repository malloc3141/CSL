"use client";

import { useEffect, useId } from "react";
import type { RefObject } from "react";
import styled from "styled-components";
import { Button } from "@/common/components";
import { useI18n } from "@/i18n";

const Dialog = styled.dialog`
  box-sizing: border-box;
  width: min(420px, calc(100% - 32px));
  padding: 24px;
  border: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
  border-radius: ${({ theme }) => theme.round.md};
  background: ${({ theme }) => theme.colors.WHITE};
  color: ${({ theme }) => theme.colors.GRAY[900]};

  &::backdrop { background: rgb(0 0 0 / 40%); }
  h2 { margin: 0; font-size: 18px; }
  p { margin: 8px 0 20px; color: ${({ theme }) => theme.colors.GRAY[500]}; font-size: 14px; }
  form { display: flex; justify-content: flex-end; gap: 8px; }
`;

type EndDiscussionDialogProps = {
  dialogRef: RefObject<HTMLDialogElement | null>;
  onConfirm: () => void;
};

// Asks before ending: the end brings up the post-discussion survey. Escape or "Cancel" closes it.
export function EndDiscussionDialog({ dialogRef, onConfirm }: EndDiscussionDialogProps) {
  const { t } = useI18n();
  const titleId = useId();

  // Closed when the page is hidden (Next keeps it in the tree): a modal dialog would block the page shown next.
  useEffect(() => {
    const element = dialogRef.current;
    return () => {
      if (element?.open) element.close();
    };
  }, [dialogRef]);

  return (
    <Dialog ref={dialogRef} aria-labelledby={titleId}>
      <h2 id={titleId}>{t("endDiscussionTitle")}</h2>
      <p>{t("endDiscussionBody")}</p>
      <form method="dialog">
        <Button type="submit" variant="ghost">
          {t("cancel")}
        </Button>
        <Button
          type="submit"
          onClick={() => {
            dialogRef.current?.close();
            onConfirm();
          }}
        >
          {t("endDiscussion")}
        </Button>
      </form>
    </Dialog>
  );
}
