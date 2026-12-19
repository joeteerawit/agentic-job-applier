// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";

vi.mock("@/lib/api/client", () => ({
  fetchDashboardStats: vi.fn().mockResolvedValue({
    source_breakdown: [
      { source: "LINKEDIN", count: 10000, pct: 80, qualified: 12, applied: 3 },
      { source: "HN_HIRING", count: 2500, pct: 20, qualified: 0, applied: 0 },
    ],
  }),
}));

import { SourcesPage } from "@/pages/SourcesPage";

it("shows the job counts of each source", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SourcesPage />
    </QueryClientProvider>,
  );

  expect(await screen.findByRole("row", { name: "LINKEDIN 10,000 80.0% 12 3" })).toBeVisible();
  expect(screen.getByRole("row", { name: "HN HIRING 2,500 20.0% 0 0" })).toBeVisible();
});
