"use client";

import { useI18n } from "@/i18n";
import styled, { css } from "styled-components";
import { SendHorizontal } from "lucide-react";

const Form = styled.form<{ $multiline: boolean }>`
  display: flex;
  gap: 8px;
  align-items: ${({ $multiline }) => ($multiline ? "flex-end" : "center")};
`;

const inputStyles = css`
  border: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
  border-radius: ${({ theme }) => theme.round.sm};
  background: ${({ theme }) => theme.colors.WHITE};
  color: ${({ theme }) => theme.colors.GRAY[900]};
  padding: 10px 12px;

  &:focus {
    outline: 2px solid ${({ theme }) => theme.colors.SLATE[600]};
    outline-offset: 1px;
  }
`;

const Input = styled.input`
  flex: 1;
  min-width: 0;
  ${inputStyles}
`;

const GrowingInput = styled.div`
  flex: 1;
  min-width: 0;
  position: relative;

  &::after {
    /* The trailing space measures a final empty line after a newline. */
    content: attr(data-value) " ";
    display: block;
    visibility: hidden;
    white-space: pre-wrap;
    overflow-wrap: break-word;
    overflow: hidden;
    box-sizing: border-box;
    border: 1px solid transparent;
    padding: 10px 12px;
    font: inherit;
    line-height: 22px;
    max-height: calc(4 * 22px + 22px);
  }
`;

const TextArea = styled.textarea`
  ${inputStyles}
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  box-sizing: border-box;
  font: inherit;
  line-height: 22px;
  overflow-wrap: break-word;
  overflow-y: auto;
  resize: none;
`;

const Send = styled.button`
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 44px;
  height: 44px;
  border: 0;
  border-radius: ${({ theme }) => theme.round.sm};
  background: ${({ theme }) => theme.colors.SLATE[600]};
  color: ${({ theme }) => theme.colors.WHITE};
  padding: 10px 12px;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;

  &:focus-visible {
    outline: 2px solid ${({ theme }) => theme.colors.SLATE[600]};
    outline-offset: 2px;
  }

  &:disabled {
    cursor: not-allowed;
    opacity: 0.5;
  }

  &:hover:not(:disabled) {
    background: ${({ theme }) => theme.colors.SLATE[700]};
  }
`;

type ComposerProps = {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  onCompositionStart?: () => void;
  onCompositionEnd?: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  multiline?: boolean;
};

export function Composer({
  value,
  onChange,
  onSubmit,
  onCompositionStart,
  onCompositionEnd,
  placeholder = "Join the discussion...",
  disabled = false,
  multiline = false,
}: ComposerProps) {
  const { t } = useI18n();
  const inputProps = { value, placeholder, disabled, "aria-label": placeholder };
  return (
    <Form
      $multiline={multiline}
      onSubmit={(event) => {
        event.preventDefault();
        if (!disabled && value.trim()) onSubmit();
      }}
    >
      {multiline ? (
        <GrowingInput data-value={value}>
          <TextArea
            {...inputProps}
            rows={1}
            onChange={(event) => onChange(event.target.value)}
            onCompositionStart={onCompositionStart}
            onCompositionEnd={(event) => onCompositionEnd?.(event.currentTarget.value)}
            onKeyDown={(event) => {
              if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing
                  || event.nativeEvent.keyCode === 229) return;
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }}
          />
        </GrowingInput>
      ) : (
        <Input
          {...inputProps}
          onChange={(event) => onChange(event.target.value)}
          onCompositionStart={onCompositionStart}
          onCompositionEnd={(event) => onCompositionEnd?.(event.currentTarget.value)}
        />
      )}
      <Send type="submit" aria-label={t("send")} title={t("send")} disabled={disabled || !value.trim()}>
        <SendHorizontal size={20} aria-hidden="true" />
      </Send>
    </Form>
  );
}
