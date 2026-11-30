import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import CounselorLeadsPanel from "@/components/CounselorLeadsPanel";

// csc-004 (DEC-SCOPE-229): the overseas counselor records walk-in leads; itc-034 (DEC-SCOPE-444, IW1) gives the IT counselor the same entry.
// ccrm-012: the panel keeps its filters in the URL.
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn() }), usePathname: () => "/overseas/counselor/leads", useSearchParams: () => new URLSearchParams() }));
beforeEach(() => {
  // a fresh Response per call: the IT panel also reads the status labels (itc-005), and a body can be read only once
  vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }), { status: 200 }))));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("CounselorLeadsPanel walk-in entry (csc-004)", () => {
  it("offers New walk-in lead to the overseas counselor", async () => {
    render(<CounselorLeadsPanel division="overseas" />);
    expect(await screen.findByRole("link", { name: "New walk-in lead" })).toHaveAttribute("href", "/overseas/counselor/leads/new");
  });

  it("offers it to the IT counselor too, on the IT portal (itc-034)", async () => {
    render(<CounselorLeadsPanel division="it" />);
    await screen.findByText("No leads have been handed to you yet.");
    expect(screen.getByRole("link", { name: "New walk-in lead" })).toHaveAttribute("href", "/it/counselor/leads/new");
  });
});
