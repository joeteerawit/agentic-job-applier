/**
 * @packageDocumentation
 *
 * Job Sources page: how many jobs each source brought in.
 */

import type { JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchDashboardStats } from "@/lib/api/client";

/**
 * Job Sources page component.
 *
 * @returns A table with one row per job source, largest first.
 */
export function SourcesPage(): JSX.Element {
  const statsQuery = useQuery({
    queryKey: ["dashboard", "stats"],
    queryFn: fetchDashboardStats,
  });
  const sources = statsQuery.data?.source_breakdown ?? [];

  return (
    <div className="p-8 max-w-[1400px] mx-auto">
      {statsQuery.isError && (
        <div className="mb-6 rounded-xl border border-error-container bg-error-container px-4 py-3 text-sm text-on-error-container">
          Failed to load job sources. Use Sync now to retry.
        </div>
      )}
      <div className="rounded-2xl p-6 ambient-shadow border border-outline-variant/20 bg-white">
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="text-xs font-bold text-on-surface-variant border-b border-outline-variant/20">
              <th className="pb-3">Source</th>
              <th className="pb-3 text-right">Jobs found</th>
              <th className="pb-3 pl-8 w-2/5">Share</th>
              <th className="pb-3 text-right">Passed screening</th>
              <th className="pb-3 text-right">Applied</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-outline-variant/20 text-on-surface">
            {sources.map((row) => (
              <tr key={row.source}>
                <th scope="row" className="py-3 font-semibold">
                  {row.source.replaceAll("_", " ")}
                </th>
                <td className="py-3 text-right font-bold tabular-nums">
                  {row.count.toLocaleString()}
                </td>
                <td className="py-3 pl-8">
                  <div className="flex items-center gap-3">
                    <div className="h-2 flex-1 rounded-full bg-surface-container-high">
                      <div
                        className="h-2 rounded-full bg-primary"
                        style={{ width: `${row.pct}%` }}
                      />
                    </div>
                    <span className="w-12 text-right text-xs tabular-nums text-on-surface-variant">
                      {row.pct.toFixed(1)}%
                    </span>
                  </div>
                </td>
                <td className="py-3 text-right tabular-nums">{row.qualified.toLocaleString()}</td>
                <td className="py-3 text-right tabular-nums">{row.applied.toLocaleString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {sources.length === 0 && !statsQuery.isError && (
          <p className="pt-4 text-sm text-on-surface-variant">
            {statsQuery.isLoading ? "Loading..." : "No jobs found yet."}
          </p>
        )}
      </div>
    </div>
  );
}
