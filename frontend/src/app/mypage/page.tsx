import { Suspense } from "react";
import { getCurrentUser, getCurrentUserId, getUserSessions } from "@/lib/csl/serverUser";
import type { SessionSummary } from "@/lib/csl/protocol";
import { MyPageView, SessionList } from "./MyPageView";

async function Sessions({ sessions }: { sessions: Promise<SessionSummary[] | null> }) {
  return <SessionList sessions={await sessions} />;
}

export default async function MyPage() {
  const userId = await getCurrentUserId();
  const sessions = userId ? getUserSessions(userId).catch(() => null) : null;
  const user = await getCurrentUser();

  return (
    <MyPageView user={user}>
      {user && sessions && (
        <Suspense fallback={<SessionList />}>
          <Sessions sessions={sessions} />
        </Suspense>
      )}
    </MyPageView>
  );
}
