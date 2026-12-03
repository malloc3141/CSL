"use client";

import styled from "styled-components";
import { useI18n } from "@/i18n";

const Group = styled.fieldset`
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;

  legend {
    margin-bottom: 8px;
    padding: 0;
    color: ${({ theme }) => theme.colors.GRAY[900]};
    font-size: 15px;
    font-weight: 600;
    line-height: 1.5;
  }
`;

const Options = styled.div`
  display: flex;
  gap: 8px;
`;

// Looks like the speed buttons of the classroom; a real radio input underneath for keyboard and screen readers.
const Option = styled.label<{ $on: boolean; $disabled: boolean }>`
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: center;
  min-width: 0;
  min-height: 40px;
  border: 1px solid ${({ theme, $on }) => ($on ? theme.colors.SLATE[600] : theme.colors.GRAY[200])};
  border-radius: ${({ theme }) => theme.round.sm};
  background: ${({ theme, $on }) => ($on ? theme.colors.SLATE[600] : theme.colors.WHITE)};
  color: ${({ theme, $on }) => ($on ? theme.colors.WHITE : theme.colors.GRAY[900])};
  font-size: 14px;
  font-weight: 600;
  cursor: ${({ $disabled }) => ($disabled ? "default" : "pointer")};
  opacity: ${({ $on, $disabled }) => ($disabled && !$on ? 0.5 : 1)};

  &:hover {
    border-color: ${({ theme, $on, $disabled }) =>
      $disabled && !$on ? theme.colors.GRAY[200] : theme.colors.SLATE[600]};
  }
  &:has(input:focus-visible) {
    outline: 2px solid ${({ theme }) => theme.colors.SLATE[600]};
    outline-offset: 2px;
  }
  input {
    position: absolute;
    width: 1px;
    height: 1px;
    opacity: 0;
    pointer-events: none;
  }
`;

const Ends = styled.div`
  display: flex;
  justify-content: space-between;
  gap: 16px;
  color: ${({ theme }) => theme.colors.GRAY[500]};
  font-size: 12px;
`;

type RatingScaleProps = {
  /** Unique per page: the radio group's name. */
  name: string;
  legend: string;
  value: number | null;
  onChange: (value: number) => void;
  lowLabel: string;
  highLabel: string;
  /** Shown but no longer changeable. */
  disabled?: boolean;
};

/** A 1-5 rating, used by the surveys before and after the discussion. */
export function RatingScale({ name, legend, value, onChange, lowLabel, highLabel, disabled = false }: RatingScaleProps) {
  const { t } = useI18n();
  return (
    <Group disabled={disabled}>
      <legend>{legend}</legend>
      <Options>
        {[1, 2, 3, 4, 5].map((option) => (
          <Option key={option} $on={value === option} $disabled={disabled}>
            <input
              type="radio"
              name={name}
              value={option}
              checked={value === option}
              aria-label={t("surveyScaleValue", { value: option, low: lowLabel, high: highLabel })}
              onChange={() => onChange(option)}
            />
            {option}
          </Option>
        ))}
      </Options>
      <Ends aria-hidden="true">
        <span>1 · {lowLabel}</span>
        <span>5 · {highLabel}</span>
      </Ends>
    </Group>
  );
}
