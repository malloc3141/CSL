"use client";

import { useI18n } from "@/i18n";
import { useTransition } from "react";
import type { ReactNode } from "react";
import Link from "next/link";
import { Languages, UserRound } from "lucide-react";
import styled from "styled-components";
import { useCurrentUser } from "@/lib/csl";

const Navigation = styled.nav<{ $compact: boolean }>`
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: ${({ $compact }) => ($compact ? "8px 16px" : "24px")};
  min-height: ${({ $compact }) => ($compact ? "56px" : "72px")};
  padding: ${({ $compact }) => ($compact ? "6px 16px 6px 24px" : "12px 24px")};
  border-bottom: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
  background: ${({ theme }) => theme.colors.WHITE};
  @media (max-width: 760px) {
    flex-wrap: wrap;
  }
`;

// Page content in the bar itself (the classroom's learning goal), between the brand and the actions. On a
// narrow screen it takes a line of its own under them.
const Middle = styled.div`
  display: flex;
  flex: 1;
  align-items: center;
  min-width: 0;
  @media (max-width: 760px) {
    order: 1;
    flex-basis: 100%;
  }
`;

const Brand = styled(Link)<{ $compact: boolean }>`
  color: ${({ theme }) => theme.colors.GRAY[900]};
  font-size: ${({ $compact }) => ($compact ? "20px" : "24px")};
  font-weight: 700;
  letter-spacing: -0.5px;
  text-decoration: none;

  &:focus-visible {
    outline: 2px solid ${({ theme }) => theme.colors.SLATE[600]};
    outline-offset: 4px;
  }
`;

const Actions = styled.div`
  display: flex;
  align-items: center;
  gap: 8px;
`;

const IconButton = styled.button`
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  padding: 0;
  border: 0;
  border-radius: ${({ theme }) => theme.round.sm};
  background: transparent;
  color: ${({ theme }) => theme.colors.SLATE[600]};
  cursor: pointer;

  &:hover {
    background: ${({ theme }) => theme.colors.GRAY[100]};
  }

  &:focus-visible {
    outline: 2px solid ${({ theme }) => theme.colors.SLATE[600]};
    outline-offset: 2px;
  }
`;

const ProfileButton = styled(IconButton)`
  width: auto;
  min-width: 44px;
  gap: 8px;
  padding-inline: 10px;
  text-decoration: none;
`;

const UserName = styled.span`
  max-width: 160px;
  overflow: hidden;
  color: ${({ theme }) => theme.colors.GRAY[900]};
  font-size: 14px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
`;

export type NavbarProps = {
  /** Default: open My page (which asks for a nickname when nobody is signed in). */
  onProfileClick?: () => void;
  onLanguageClick?: () => void;
  /** A lower bar, for pages that need the height (the classroom). */
  compact?: boolean;
  /** Shown in the bar between the brand and the actions. */
  children?: ReactNode;
};

export function LanguageButton({ onClick }: { onClick?: () => void }) {
  const { locale, setLocale, t } = useI18n();
  const [pending, startTransition] = useTransition();
  const switchLanguage = () => startTransition(() => setLocale(locale === "en" ? "ko" : "en"));

  return (
    <IconButton
      type="button"
      aria-label={t("switchLanguage")}
      title={t("switchLanguage")}
      onClick={onClick ?? switchLanguage}
      disabled={pending}
    >
      <Languages size={22} aria-hidden="true" />
    </IconButton>
  );
}

export function Navbar({ onProfileClick, onLanguageClick, compact = false, children }: NavbarProps) {
  const { t } = useI18n();
  const user = useCurrentUser();
  const profileLabel = user ? t("myPageUser", { name: user.name }) : t("signIn");
  const profileContent = (
    <>
      <UserRound size={22} aria-hidden="true" />
      {user ? <UserName>{user.name}</UserName> : null}
    </>
  );

  return (
    <Navigation aria-label={t("navigation")} $compact={compact}>
      <Brand href="/" aria-label={t("home")} $compact={compact}>CSL</Brand>
      {children !== undefined && <Middle>{children}</Middle>}
      <Actions>
        {onProfileClick ? (
          <ProfileButton type="button" aria-label={profileLabel} title={profileLabel} onClick={onProfileClick}>
            {profileContent}
          </ProfileButton>
        ) : (
          <ProfileButton as={Link} href="/mypage" prefetch aria-label={profileLabel} title={profileLabel}>
            {profileContent}
          </ProfileButton>
        )}
        <LanguageButton onClick={onLanguageClick} />
      </Actions>
    </Navigation>
  );
}
