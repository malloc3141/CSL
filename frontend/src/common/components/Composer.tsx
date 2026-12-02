"use client";

import { useI18n } from "@/i18n";
import styled from "styled-components";
import { SendHorizontal } from "lucide-react";

const Form = styled.form`
  display: flex;
  gap: 8px;
  align-items: center;
`;

const Input = styled.input`
  flex: 1;
  min-width: 0;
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
};

export function Composer({
  value,
  onChange,
  onSubmit,
  onCompositionStart,
  onCompositionEnd,
  placeholder = "Join the discussion...",
  disabled = false,
}: ComposerProps) {
  const { t } = useI18n();
  return (
    <Form
      onSubmit={(event) => {
        event.preventDefault();
        if (!disabled && value.trim()) onSubmit();
      }}
    >
      <Input
        value={value}
        placeholder={placeholder}
        disabled={disabled}
        aria-label={placeholder}
        onChange={(event) => onChange(event.target.value)}
        onCompositionStart={onCompositionStart}
        onCompositionEnd={(event) => onCompositionEnd?.(event.currentTarget.value)}
      />
      <Send type="submit" aria-label={t("send")} title={t("send")} disabled={disabled || !value.trim()}>
        <SendHorizontal size={20} aria-hidden="true" />
      </Send>
    </Form>
  );
}
