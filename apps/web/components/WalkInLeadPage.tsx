import Link from "next/link";
import { notFound } from "next/navigation";

import { accessUnavailable } from "@/components/AccessUnavailable";
import NewLeadForm from "@/components/NewLeadForm";
import PortalShell from "@/components/PortalShell";
import { serverApi } from "@/lib/api";
import { WALK_IN_LEADS_URL } from "@/lib/leadHandover";
import { PORTAL_NAV } from "@/lib/navigation";
import type { User } from "@/lib/types";

const TEAM_LABEL = { it: "IT", overseas: "Overseas" } as const;

// csc-004 (DEC-SCOPE-229; W1, W4, W5) and itc-034 (DEC-SCOPE-444; IW1): a counselor records a walk-in as a lead in their own team. It is
// theirs, a telecaller of that team is assigned by the distribution rules (read-only for them), and it opens in My leads. The API is the
// gate; any other role or team never sees this page.
export default async function WalkInLeadPage({ division }: { division: "it" | "overseas" }) {
  let user: User;
  try {
    user = await serverApi<User>("/api/v1/auth/me");
  } catch (e) {
    return accessUnavailable(e, `/${division}/login`);
  }
  if (user.role !== "counselor" || user.division !== division) notFound();
  const leads = `/${division}/counselor/leads`;
  return (
    <PortalShell nav={PORTAL_NAV[`${division}/counselor`] ?? []} roleLabel="Counselor" userName={user.full_name}>
      <div className="portal-content">
        <p style={{ margin: "0 0 12px" }}><Link href={leads}>← Back to my leads</Link></p>
        <div className="portal-title">
          <div>
            <div className="eyebrow">Leads</div>
            <h2>New walk-in lead</h2>
            <p className="muted">
              For a student who came to the office. The lead is yours; a telecaller from the {TEAM_LABEL[division]} team is also assigned and can
              see it. We check the mobile number and email against every lead first, so a person is never entered twice.
            </p>
          </div>
        </div>
        <NewLeadForm basePath={leads} apiBase={WALK_IN_LEADS_URL} initial={{ source: "walk_in" }} team={division} />
      </div>
    </PortalShell>
  );
}
