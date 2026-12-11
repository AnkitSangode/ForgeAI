"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertCircle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock3,
  Code2,
  FileCode2,
  GitBranch,
  Loader2,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Terminal,
  XCircle,
} from "lucide-react";

import DashboardLayout from "@/components/layout/dashboard-layout";

type ReviewStatus = "Pending" | "Approved" | "Rejected";
type Severity = "Critical" | "High" | "Medium" | "Low";

type ApiFinding = {
  severity: string;
  file_path: string;
  description: string;
  recommendation: string;
};

type ApiCodeChange = {
  file_path: string;
  change_type: string;
  unified_diff: string;
  explanation: string;
};

type ApiTestEvidence = {
  command: string;
  exit_code: number;
  stdout: string;
  stderr: string;
  timed_out: boolean;
};

type ApiApprovalItem = {
  approval_id: string;
  task_id: string;
  agent_run_id: string | null;
  patch_sha256: string;
  status: string;
  run_status: string | null;
  execution_status: string | null;
  execution_error: string | null;
  sandbox_id: string | null;
  approved_by: string | null;
  created_at: string | null;
  decided_at: string | null;
  consumed_at: string | null;
  task_title: string;
  task_description: string;
  repository_url: string;
  review_decision: string | null;
  review_summary: string | null;
  findings: ApiFinding[];
  strengths: string[];
  tests_to_run: string[];
  test_results: ApiTestEvidence[];
  changes: ApiCodeChange[];
  unified_diff: string;
};

type Finding = {
  id: number;
  severity: Severity;
  title: string;
  description: string;
  file: string;
  recommendation: string;
};

type ParsedDiffLine = {
  type: "header" | "hunk" | "context" | "add" | "remove";
  oldLine: number | "";
  newLine: number | "";
  content: string;
};

type Review = {
  id: string;
  taskId: string;
  agentRunId: string | null;
  patchSha256: string;
  title: string;
  repository: string;
  branch: string;
  status: ReviewStatus;
  runStatus: string;
  executionStatus: string | null;
  executionError: string | null;
  sandboxId: string | null;
  time: string;
  summary: string;
  reviewDecision: string | null;
  filesChanged: number;
  additions: number;
  deletions: number;
  score: number;
  findings: Finding[];
  strengths: string[];
  testsToRun: string[];
  testResults: ApiTestEvidence[];
  changes: ApiCodeChange[];
  unifiedDiff: string;
};

const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") || "http://localhost:8000";

const PYTHON_TOKEN_REGEX =
  /(#.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:def|return|if|elif|else|for|while|with|as|import|from|try|except|raise|class|in|is|not|and|or|None|True|False|pass|break|continue)\b|\b(?:ValueError|TypeError|ZeroDivisionError|Exception|RuntimeError|KeyError|IndexError|pytest)\b|\b\d+(?:\.\d+)?\b)/g;

function renderHighlightedCode(code: string, lineType: ParsedDiffLine["type"]) {
  if (!code) return " ";

  const parts = code.split(PYTHON_TOKEN_REGEX);

  return parts.map((part, i) => {
    if (!part) return null;

    if (part.startsWith("#")) {
      return (
        <span key={i} className="italic text-zinc-500">
          {part}
        </span>
      );
    }
    if (part.startsWith('"') || part.startsWith("'")) {
      return (
        <span key={i} className="text-amber-300">
          {part}
        </span>
      );
    }
    if (
      /^(?:def|return|if|elif|else|for|while|with|as|import|from|try|except|raise|class|in|is|not|and|or|None|True|False|pass|break|continue)$/.test(
        part
      )
    ) {
      return (
        <span key={i} className="font-medium text-violet-400">
          {part}
        </span>
      );
    }
    if (
      /^(?:ValueError|TypeError|ZeroDivisionError|Exception|RuntimeError|KeyError|IndexError|pytest)$/.test(
        part
      )
    ) {
      return (
        <span key={i} className="text-sky-400">
          {part}
        </span>
      );
    }
    if (/^\d+(?:\.\d+)?$/.test(part)) {
      return (
        <span key={i} className="text-orange-300">
          {part}
        </span>
      );
    }

    const baseColor =
      lineType === "add"
        ? "text-emerald-200"
        : lineType === "remove"
          ? "text-rose-200"
          : "text-zinc-200";

    return (
      <span key={i} className={baseColor}>
        {part}
      </span>
    );
  });
}

function getAuthToken(): string | null {
  if (typeof window === "undefined") return null;

  const directKeys = [
    "access_token",
    "token",
    "forgeai_access_token",
    "forgeai_token",
    "auth_token",
  ];

  for (const key of directKeys) {
    const raw = window.localStorage.getItem(key);
    if (!raw) continue;
    if (raw.startsWith("{")) {
      try {
        const parsed = JSON.parse(raw);
        const nested = parsed?.access_token || parsed?.token;
        if (typeof nested === "string" && nested) return nested;
      } catch {
        // ignore non-JSON strings
      }
    } else {
      return raw;
    }
  }

  for (let i = 0; i < window.localStorage.length; i++) {
    const key = window.localStorage.key(i);
    if (!key) continue;
    const raw = window.localStorage.getItem(key);
    if (raw && raw.startsWith("{")) {
      try {
        const parsed = JSON.parse(raw);
        const nested =
          parsed?.access_token ||
          parsed?.state?.accessToken ||
          parsed?.state?.token;
        if (typeof nested === "string" && nested) return nested;
      } catch {
        // ignore
      }
    }
  }

  return null;
}

function normalizeStatus(raw: string): ReviewStatus {
  const lower = raw.toLowerCase();
  if (lower === "approved") return "Approved";
  if (lower === "rejected") return "Rejected";
  return "Pending";
}

function normalizeSeverity(raw: string): Severity {
  const lower = raw.toLowerCase();
  if (lower === "critical") return "Critical";
  if (lower === "high") return "High";
  if (lower === "low") return "Low";
  return "Medium";
}

function formatRelativeTime(iso: string | null): string {
  if (!iso) return "Just now";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const diffSec = Math.max(1, Math.floor((Date.now() - date.getTime()) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  return `${Math.floor(diffHr / 24)}d ago`;
}

function extractRepoLabel(repoUrl: string): string {
  return repoUrl
    .replace(/^https?:\/\/(www\.)?github\.com\//i, "")
    .replace(/\.git$/i, "");
}

function parseUnifiedDiff(diffText: string): {
  lines: ParsedDiffLine[];
  additions: number;
  deletions: number;
} {
  if (!diffText.trim()) {
    return { lines: [], additions: 0, deletions: 0 };
  }

  const rawLines = diffText.split(/\r?\n/);
  const parsed: ParsedDiffLine[] = [];
  let oldNum = 0;
  let newNum = 0;
  let additions = 0;
  let deletions = 0;

  for (const line of rawLines) {
    if (
      line.startsWith("--- ") ||
      line.startsWith("+++ ") ||
      line.startsWith("diff --git ")
    ) {
      parsed.push({
        type: "header",
        oldLine: "",
        newLine: "",
        content: line,
      });
      continue;
    }

    if (line.startsWith("@@")) {
      const match = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (match) {
        oldNum = Number.parseInt(match[1], 10);
        newNum = Number.parseInt(match[2], 10);
      }
      parsed.push({
        type: "hunk",
        oldLine: "",
        newLine: "",
        content: line,
      });
      continue;
    }

    if (line.startsWith("+")) {
      additions += 1;
      parsed.push({
        type: "add",
        oldLine: "",
        newLine: newNum || "",
        content: line.slice(1),
      });
      if (newNum) newNum += 1;
    } else if (line.startsWith("-")) {
      deletions += 1;
      parsed.push({
        type: "remove",
        oldLine: oldNum || "",
        newLine: "",
        content: line.slice(1),
      });
      if (oldNum) oldNum += 1;
    } else {
      const content = line.startsWith(" ") ? line.slice(1) : line;
      parsed.push({
        type: "context",
        oldLine: oldNum || "",
        newLine: newNum || "",
        content,
      });
      if (oldNum) oldNum += 1;
      if (newNum) newNum += 1;
    }
  }

  return { lines: parsed, additions, deletions };
}

function mapApprovalToReview(item: ApiApprovalItem): Review {
  const { additions, deletions } = parseUnifiedDiff(item.unified_diff);
  const findings: Finding[] = (item.findings || []).map((f, idx) => ({
    id: idx + 1,
    severity: normalizeSeverity(f.severity),
    title: f.description.slice(0, 72) || `Finding #${idx + 1}`,
    description: f.description,
    file: f.file_path,
    recommendation: f.recommendation,
  }));

  const penalty = findings.reduce((sum, f) => {
    if (f.severity === "Critical") return sum + 30;
    if (f.severity === "High") return sum + 20;
    if (f.severity === "Medium") return sum + 10;
    return sum + 5;
  }, 0);

  return {
    id: item.approval_id,
    taskId: item.task_id,
    agentRunId: item.agent_run_id,
    patchSha256: item.patch_sha256,
    title: item.task_title,
    repository: extractRepoLabel(item.repository_url),
    branch: "main",
    status: normalizeStatus(item.status),
    runStatus: item.run_status || "awaiting_approval",
    executionStatus: item.execution_status,
    executionError: item.execution_error,
    sandboxId: item.sandbox_id,
    time: formatRelativeTime(item.created_at),
    summary: item.review_summary || "AI-generated patch ready for human approval.",
    reviewDecision: item.review_decision,
    filesChanged: item.changes.length || (item.unified_diff ? 1 : 0),
    additions,
    deletions,
    score: Math.max(10, 100 - penalty),
    findings,
    strengths: item.strengths || [],
    testsToRun: item.tests_to_run || [],
    testResults: item.test_results || [],
    changes: item.changes || [],
    unifiedDiff: item.unified_diff || "",
  };
}

const severityStyles: Record<Severity, string> = {
  Critical: "border-red-500/30 bg-red-500/10 text-red-400",
  High: "border-orange-500/30 bg-orange-500/10 text-orange-400",
  Medium: "border-yellow-500/30 bg-yellow-500/10 text-yellow-400",
  Low: "border-blue-500/30 bg-blue-500/10 text-blue-400",
};

const statusStyles: Record<ReviewStatus, string> = {
  Pending: "border-yellow-500/30 bg-yellow-500/10 text-yellow-400",
  Approved: "border-green-500/30 bg-green-500/10 text-green-400",
  Rejected: "border-red-500/30 bg-red-500/10 text-red-400",
};

export default function ReviewsPage() {
  const [reviews, setReviews] = useState<Review[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [filter, setFilter] = useState("All");
  const [search, setSearch] = useState("");
  const [activeFinding, setActiveFinding] = useState<number | null>(null);
  const [showAllFindings, setShowAllFindings] = useState(true);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [actionBanner, setActionBanner] = useState<string | null>(null);

  const fetchReviews = useCallback(async (): Promise<Review[]> => {
    setLoading(true);
    setErrorMessage(null);

    try {
      const token = getAuthToken();
      const response = await fetch(`${API_BASE_URL}/api/v1/approvals`, {
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        credentials: "include",
      });

      if (!response.ok) {
        const errBody = await response.json().catch(() => ({}));
        throw new Error(
          errBody.detail || `Failed to load code reviews (${response.status}).`
        );
      }

      const data: ApiApprovalItem[] = await response.json();
      const mapped = data.map(mapApprovalToReview);
      setReviews(mapped);

      setSelectedId((prev) => {
        if (prev && mapped.some((r) => r.id === prev)) return prev;
        return mapped[0]?.id ?? null;
      });
      return mapped;
    } catch (err) {
      setErrorMessage(
        err instanceof Error ? err.message : "Failed to load code reviews."
      );
      return [];
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchReviews();
  }, [fetchReviews]);

  const selectedReview = useMemo(
    () => reviews.find((review) => review.id === selectedId) ?? null,
    [reviews, selectedId]
  );

  const parsedDiff = useMemo(
    () => parseUnifiedDiff(selectedReview?.unifiedDiff || ""),
    [selectedReview?.unifiedDiff]
  );

  const filteredReviews = useMemo(() => {
    return reviews.filter((review) => {
      const matchesFilter = filter === "All" || review.status === filter;
      const matchesSearch =
        review.title.toLowerCase().includes(search.toLowerCase()) ||
        review.repository.toLowerCase().includes(search.toLowerCase()) ||
        review.id.toLowerCase().includes(search.toLowerCase());

      return matchesFilter && matchesSearch;
    });
  }, [reviews, filter, search]);

  const pendingCount = reviews.filter((r) => r.status === "Pending").length;
  const approvedCount = reviews.filter((r) => r.status === "Approved").length;
  const findingsCount = reviews.reduce((total, r) => total + r.findings.length, 0);

  async function submitDecision(decision: "approve" | "reject") {
    if (!selectedReview || submitting) return;

    setSubmitting(true);
    setErrorMessage(null);
    setActionBanner(null);

    try {
      const token = getAuthToken();
      const response = await fetch(
        `${API_BASE_URL}/api/v1/approvals/${selectedReview.id}/decision`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
          },
          credentials: "include",
          body: JSON.stringify({ decision }),
        }
      );

      if (!response.ok) {
        const errBody = await response.json().catch(() => ({}));
        throw new Error(
          errBody.detail || `Failed to submit decision (${response.status}).`
        );
      }

      const updated = await fetchReviews();
      const refreshed = updated.find((r) => r.id === selectedReview.id);

      if (decision === "reject") {
        setActionBanner("Patch rejected. The agent run has been marked as rejected.");
      } else if (refreshed?.executionStatus === "succeeded") {
        setActionBanner(
          `Patch applied and verified successfully in sandbox${
            refreshed.sandboxId ? ` (${refreshed.sandboxId})` : ""
          }.`
        );
      } else if (refreshed?.executionStatus === "failed") {
        setErrorMessage(
          refreshed.executionError ||
            "Patch was approved, but sandbox execution failed."
        );
      } else {
        setActionBanner("Patch approved and queued for sandbox execution.");
      }
    } catch (err) {
      setErrorMessage(
        err instanceof Error ? err.message : "Failed to submit review decision."
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <DashboardLayout>
      <div className="space-y-6 pb-10">
        {/* Page heading */}
        <div className="flex flex-col justify-between gap-4 md:flex-row md:items-center">
          <div>
            <div className="mb-2 flex items-center gap-2 text-sm text-zinc-500">
              <span>Workspace</span>
              <ChevronRight size={14} />
              <span className="text-zinc-300">Code Reviews</span>
            </div>
            <h1 className="text-2xl font-semibold text-white">Code Reviews</h1>
            <p className="mt-1 text-sm text-zinc-400">
              Inspect AI-generated patches and findings before execution.
            </p>
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={() => fetchReviews()}
              disabled={loading}
              className="flex items-center gap-2 rounded-lg border border-[#303039] bg-[#111114] px-3 py-2 text-sm text-zinc-300 transition hover:border-zinc-600 hover:text-white disabled:opacity-50"
            >
              <RefreshCw size={15} className={loading ? "animate-spin" : ""} />
              Refresh
            </button>
            <div className="flex items-center gap-2 rounded-lg border border-violet-500/20 bg-violet-500/10 px-3 py-2 text-sm text-violet-300">
              <Sparkles size={16} />
              AI Review Center
            </div>
          </div>
        </div>

        {errorMessage && (
          <div className="flex items-center gap-2 rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300">
            <AlertCircle size={16} className="shrink-0" />
            <span>{errorMessage}</span>
          </div>
        )}

        {actionBanner && (
          <div className="flex items-center gap-2 rounded-lg border border-green-500/30 bg-green-500/10 px-4 py-3 text-sm text-green-300">
            <CheckCircle2 size={16} className="shrink-0" />
            <span>{actionBanner}</span>
          </div>
        )}

        {/* Summary cards */}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <SummaryCard
            label="Total Reviews"
            value={reviews.length.toString().padStart(2, "0")}
            detail="Prepared patch approvals"
            icon={<Code2 size={19} />}
          />
          <SummaryCard
            label="Pending Reviews"
            value={pendingCount.toString().padStart(2, "0")}
            detail="Awaiting human decision"
            icon={<Clock3 size={19} />}
            accent="text-yellow-400"
          />
          <SummaryCard
            label="Approved"
            value={approvedCount.toString().padStart(2, "0")}
            detail="Approved for execution"
            icon={<CheckCircle2 size={19} />}
            accent="text-green-400"
          />
          <SummaryCard
            label="AI Findings"
            value={findingsCount.toString().padStart(2, "0")}
            detail="Across all review records"
            icon={<ShieldCheck size={19} />}
            accent="text-violet-400"
          />
        </div>

        {/* Main review workspace */}
        <div className="grid min-w-0 grid-cols-1 gap-5 xl:grid-cols-[340px_minmax(0,1fr)]">
          {/* Review queue */}
          <section className="dashboard-card min-w-0 overflow-hidden rounded-xl border border-[#27272f] bg-[#111114]">
            <div className="border-b border-[#27272f] p-4">
              <div className="flex items-center justify-between">
                <h2 className="font-semibold text-white">Review Queue</h2>
                <span className="rounded-md bg-zinc-800 px-2 py-1 text-xs text-zinc-400">
                  {filteredReviews.length} reviews
                </span>
              </div>

              <div className="relative mt-4">
                <Search
                  size={16}
                  className="absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500"
                />
                <input
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder="Search reviews..."
                  className="w-full rounded-lg border border-[#303039] bg-[#09090b] py-2.5 pl-9 pr-3 text-sm text-white outline-none placeholder:text-zinc-600 focus:border-violet-500"
                />
              </div>

              <div className="mt-3 flex flex-wrap gap-1.5">
                {["All", "Pending", "Approved", "Rejected"].map((item) => (
                  <button
                    key={item}
                    onClick={() => setFilter(item)}
                    className={`rounded-md px-2.5 py-1.5 text-xs transition ${
                      filter === item
                        ? "bg-violet-500/20 text-violet-300"
                        : "bg-zinc-900 text-zinc-500 hover:text-zinc-300"
                    }`}
                  >
                    {item}
                  </button>
                ))}
              </div>
            </div>

            <div className="divide-y divide-[#27272f]">
              {loading && reviews.length === 0 ? (
                <div className="flex items-center justify-center gap-2 p-8 text-sm text-zinc-400">
                  <Loader2 size={16} className="animate-spin" />
                  Loading reviews...
                </div>
              ) : (
                filteredReviews.map((review) => (
                  <button
                    key={review.id}
                    onClick={() => {
                      setSelectedId(review.id);
                      setActiveFinding(review.findings[0]?.id ?? null);
                      setActionBanner(null);
                      setErrorMessage(null);
                    }}
                    className={`w-full p-4 text-left transition hover:bg-white/[0.03] ${
                      selectedId === review.id
                        ? "border-l-2 border-violet-500 bg-violet-500/[0.06]"
                        : "border-l-2 border-transparent"
                    }`}
                  >
                    <div className="mb-2 flex items-start justify-between gap-2">
                      <span className="line-clamp-2 text-sm font-medium text-zinc-200">
                        {review.title}
                      </span>
                      <ChevronRight
                        size={15}
                        className="mt-0.5 shrink-0 text-zinc-600"
                      />
                    </div>

                    <div className="flex items-center gap-1.5 text-xs text-zinc-500">
                      <Code2 size={13} />
                      {review.repository}
                    </div>

                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <span
                          className={`rounded-md border px-2 py-1 text-[10px] ${statusStyles[review.status]}`}
                        >
                          {review.status}
                        </span>
                        {review.executionStatus === "succeeded" && (
                          <span className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-[10px] text-emerald-300">
                            Executed
                          </span>
                        )}
                      </div>
                      <span className="text-[11px] text-zinc-600">{review.time}</span>
                    </div>

                    <div className="mt-3 flex items-center justify-between text-xs text-zinc-500">
                      <span className="font-mono text-[11px]">
                        {review.patchSha256.slice(0, 10)}...
                      </span>
                      <span>{review.findings.length} findings</span>
                    </div>
                  </button>
                ))
              )}

              {!loading && filteredReviews.length === 0 && (
                <div className="p-8 text-center text-sm text-zinc-500">
                  No code reviews found.
                </div>
              )}
            </div>
          </section>

          {/* Selected review details */}
          <div className="min-w-0 space-y-5">
            {selectedReview ? (
              <>
                {/* Review header */}
                <section className="dashboard-card rounded-xl border border-[#27272f] bg-[#111114] p-5">
                  <div className="flex flex-col justify-between gap-4 lg:flex-row">
                    <div className="min-w-0">
                      <div className="mb-2 flex flex-wrap items-center gap-2">
                        <span className="rounded-md border border-violet-500/20 bg-violet-500/10 px-2 py-1 font-mono text-xs text-violet-300">
                          {selectedReview.id.slice(0, 8)}
                        </span>
                        <span
                          className={`rounded-md border px-2 py-1 text-xs ${statusStyles[selectedReview.status]}`}
                        >
                          {selectedReview.status}
                        </span>
                        {selectedReview.executionStatus && (
                          <span
                            className={`rounded-md border px-2 py-1 text-xs ${
                              selectedReview.executionStatus === "succeeded"
                                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                                : selectedReview.executionStatus === "failed"
                                  ? "border-red-500/30 bg-red-500/10 text-red-300"
                                  : "border-blue-500/30 bg-blue-500/10 text-blue-300"
                            }`}
                          >
                            Execution: {selectedReview.executionStatus}
                          </span>
                        )}
                        {selectedReview.reviewDecision && (
                          <span className="rounded-md border border-zinc-700 bg-zinc-800/70 px-2 py-1 text-xs text-zinc-300">
                            AI Reviewer: {selectedReview.reviewDecision}
                          </span>
                        )}
                      </div>

                      <h2 className="text-lg font-semibold text-white">
                        {selectedReview.title}
                      </h2>

                      <p className="mt-1.5 text-xs leading-5 text-zinc-400">
                        {selectedReview.summary}
                      </p>

                      <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-zinc-500">
                        <span className="flex items-center gap-1.5">
                          <Code2 size={13} />
                          {selectedReview.repository}
                        </span>
                        <span className="flex items-center gap-1.5">
                          <GitBranch size={13} />
                          {selectedReview.branch}
                        </span>
                        <span className="font-mono text-[11px]">
                          SHA-256: {selectedReview.patchSha256.slice(0, 16)}...
                        </span>
                      </div>
                    </div>

                    <div className="flex shrink-0 items-center gap-3 rounded-lg border border-[#303039] bg-[#09090b] px-4 py-3">
                      <div className="text-center">
                        <div className="text-2xl font-semibold text-white">
                          {selectedReview.score}
                        </div>
                        <div className="text-[10px] uppercase tracking-wider text-zinc-500">
                          AI Score
                        </div>
                      </div>
                      <div className="h-10 w-px bg-[#303039]" />
                      <div>
                        <div className="text-xs text-emerald-400">
                          +{selectedReview.additions}
                        </div>
                        <div className="text-xs text-rose-400">
                          -{selectedReview.deletions}
                        </div>
                      </div>
                    </div>
                  </div>

                  <div className="mt-5 grid grid-cols-3 gap-3 border-t border-[#27272f] pt-4">
                    <Metric label="Files changed" value={selectedReview.filesChanged} />
                    <Metric
                      label="Additions"
                      value={`+${selectedReview.additions}`}
                      green
                    />
                    <Metric
                      label="Deletions"
                      value={`-${selectedReview.deletions}`}
                      red
                    />
                  </div>
                </section>

                {/* Sandbox Execution & Test Evidence */}
                {selectedReview.executionStatus && (
                  <section
                    className={`dashboard-card rounded-xl border p-5 ${
                      selectedReview.executionStatus === "succeeded"
                        ? "border-emerald-500/30 bg-emerald-500/[0.04]"
                        : selectedReview.executionStatus === "failed"
                          ? "border-red-500/30 bg-red-500/[0.04]"
                          : "border-[#27272f] bg-[#111114]"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        {selectedReview.executionStatus === "succeeded" ? (
                          <CheckCircle2 size={18} className="text-emerald-400" />
                        ) : selectedReview.executionStatus === "failed" ? (
                          <XCircle size={18} className="text-red-400" />
                        ) : (
                          <Loader2 size={18} className="animate-spin text-blue-400" />
                        )}
                        <h3 className="text-sm font-semibold text-white">
                          {selectedReview.executionStatus === "succeeded"
                            ? "Patch Applied & Verified in Sandbox"
                            : selectedReview.executionStatus === "failed"
                              ? "Sandbox Patch Execution Failed"
                              : `Sandbox Execution: ${selectedReview.executionStatus}`}
                        </h3>
                      </div>

                      {selectedReview.sandboxId && (
                        <span className="rounded-md border border-[#303039] bg-[#09090b] px-2.5 py-1 font-mono text-[11px] text-zinc-400">
                          Sandbox: {selectedReview.sandboxId}
                        </span>
                      )}
                    </div>

                    {selectedReview.executionError && (
                      <p className="mt-2 text-xs text-red-300">
                        {selectedReview.executionError}
                      </p>
                    )}

                    {selectedReview.testResults.length > 0 ? (
                      <div className="mt-4 space-y-3">
                        {selectedReview.testResults.map((tr, idx) => (
                          <div
                            key={idx}
                            className="overflow-hidden rounded-lg border border-[#303039] bg-[#09090b]"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#27272f] px-3 py-2 text-xs">
                              <span className="flex items-center gap-1.5 font-mono text-zinc-300">
                                <Terminal size={13} className="text-violet-400" />
                                {tr.command}
                              </span>
                              <span
                                className={`rounded px-2 py-0.5 text-[11px] font-medium ${
                                  tr.exit_code === 0
                                    ? "bg-emerald-500/15 text-emerald-400"
                                    : "bg-red-500/15 text-red-400"
                                }`}
                              >
                                {tr.exit_code === 0
                                  ? "PASSED (exit 0)"
                                  : `FAILED (exit ${tr.exit_code})`}
                              </span>
                            </div>
                            {(tr.stdout || tr.stderr) && (
                              <pre className="max-h-48 overflow-auto p-3 font-mono text-[11px] leading-5 text-zinc-300">
                                {tr.stdout || tr.stderr}
                              </pre>
                            )}
                          </div>
                        ))}
                      </div>
                    ) : (
                      selectedReview.executionStatus === "succeeded" && (
                        <p className="mt-2 text-xs text-zinc-400">
                          Patch applied and verified via Git & file integrity checks.
                        </p>
                      )
                    )}
                  </section>
                )}

                {/* AI findings */}
                <section className="dashboard-card overflow-hidden rounded-xl border border-[#27272f] bg-[#111114]">
                  <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#27272f] p-4">
                    <div className="flex items-center gap-2">
                      <div className="rounded-lg bg-violet-500/10 p-2 text-violet-300">
                        <Sparkles size={17} />
                      </div>
                      <div>
                        <h3 className="text-sm font-semibold text-white">
                          AI Review Findings
                        </h3>
                        <p className="text-xs text-zinc-500">
                          Findings and strengths reported by ReviewerAgent
                        </p>
                      </div>
                    </div>

                    <button
                      onClick={() => setShowAllFindings((current) => !current)}
                      className="flex items-center gap-1 text-xs text-zinc-400 hover:text-white"
                    >
                      {showAllFindings ? "Collapse" : "Expand"}
                      <ChevronDown
                        size={14}
                        className={showAllFindings ? "rotate-180" : ""}
                      />
                    </button>
                  </div>

                  {showAllFindings && (
                    <div className="space-y-4 p-4">
                      {selectedReview.findings.length === 0 ? (
                        <div className="flex flex-col items-center py-6 text-center">
                          <CheckCircle2 size={28} className="text-green-400" />
                          <p className="mt-3 text-sm font-medium text-white">
                            No blocking issues found
                          </p>
                          <p className="mt-1 text-xs text-zinc-500">
                            The AI Reviewer reported zero issues for this patch.
                          </p>
                        </div>
                      ) : (
                        <div className="space-y-3">
                          {selectedReview.findings.map((finding) => (
                            <button
                              key={finding.id}
                              onClick={() => setActiveFinding(finding.id)}
                              className={`w-full rounded-lg border p-4 text-left transition ${
                                activeFinding === finding.id
                                  ? "border-violet-500/40 bg-violet-500/[0.06]"
                                  : "border-[#303039] bg-[#0d0d10] hover:border-zinc-600"
                              }`}
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex items-center gap-2">
                                  <AlertCircle
                                    size={16}
                                    className={
                                      finding.severity === "Critical" ||
                                      finding.severity === "High"
                                        ? "text-red-400"
                                        : "text-yellow-400"
                                    }
                                  />
                                  <span className="text-sm font-medium text-zinc-200">
                                    {finding.title}
                                  </span>
                                </div>
                                <span
                                  className={`rounded-md border px-2 py-1 text-[10px] ${severityStyles[finding.severity]}`}
                                >
                                  {finding.severity}
                                </span>
                              </div>

                              <p className="mt-2 text-xs leading-5 text-zinc-400">
                                {finding.description}
                              </p>

                              <div className="mt-3 flex flex-wrap items-center gap-2 text-[11px] text-zinc-500">
                                <FileCode2 size={13} />
                                {finding.file}
                              </div>

                              {finding.recommendation && (
                                <div className="mt-3 rounded-lg border border-violet-500/20 bg-violet-500/[0.06] p-3">
                                  <p className="text-xs font-semibold text-violet-300">
                                    Suggested recommendation
                                  </p>
                                  <p className="mt-1 text-xs leading-5 text-zinc-300">
                                    {finding.recommendation}
                                  </p>
                                </div>
                              )}
                            </button>
                          ))}
                        </div>
                      )}

                      {selectedReview.strengths.length > 0 && (
                        <div className="rounded-lg border border-green-500/20 bg-green-500/[0.05] p-3">
                          <p className="text-xs font-semibold text-green-300">
                            Reviewer Strengths
                          </p>
                          <ul className="mt-1.5 list-disc space-y-1 pl-4 text-xs text-zinc-300">
                            {selectedReview.strengths.map((s, i) => (
                              <li key={i}>{s}</li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                  )}
                </section>

                {/* Code diff */}
                <section className="dashboard-card overflow-hidden rounded-xl border border-[#27272f] bg-[#111114]">
                  <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#27272f] p-4">
                    <div>
                      <h3 className="text-sm font-semibold text-white">
                        Code Changes
                      </h3>
                      <p className="mt-1 text-xs text-zinc-400">
                        {selectedReview.changes.map((c) => c.file_path).join(", ") ||
                          "Prepared unified diff"}
                      </p>
                    </div>
                    <div className="flex items-center gap-3 text-xs font-medium">
                      <span className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-emerald-400">
                        + {selectedReview.additions} added
                      </span>
                      <span className="rounded-md border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 text-rose-400">
                        - {selectedReview.deletions} removed
                      </span>
                    </div>
                  </div>

                  {parsedDiff.lines.length === 0 ? (
                    <div className="p-6 text-center text-xs text-zinc-500">
                      No diff lines available for this approval record.
                    </div>
                  ) : (
                    <div className="overflow-x-auto">
                      <div className="min-w-[650px] font-mono text-xs">
                        {parsedDiff.lines.map((line, index) => {
                          if (line.type === "header") {
                            const isNewFile = line.content.startsWith("+++ ");
                            return (
                              <div
                                key={index}
                                className={`border-b border-[#27272f] px-4 py-1.5 font-medium ${
                                  isNewFile
                                    ? "bg-emerald-500/[0.06] text-emerald-400"
                                    : "bg-rose-500/[0.06] text-rose-400"
                                }`}
                              >
                                {line.content}
                              </div>
                            );
                          }

                          if (line.type === "hunk") {
                            return (
                              <div
                                key={index}
                                className="border-b border-[#27272f] bg-violet-500/[0.08] px-4 py-1.5 text-violet-300"
                              >
                                {line.content}
                              </div>
                            );
                          }

                          return (
                            <div
                              key={index}
                              className={`flex min-h-7 ${
                                line.type === "add"
                                  ? "border-l-2 border-emerald-400 bg-emerald-500/[0.14]"
                                  : line.type === "remove"
                                    ? "border-l-2 border-rose-400 bg-rose-500/[0.14]"
                                    : "border-l-2 border-transparent hover:bg-white/[0.02]"
                              }`}
                            >
                              <span
                                className={`w-10 shrink-0 select-none border-r border-[#27272f] px-2 py-1 text-right ${
                                  line.type === "remove"
                                    ? "text-rose-400/80"
                                    : "text-zinc-600"
                                }`}
                              >
                                {line.oldLine}
                              </span>
                              <span
                                className={`w-10 shrink-0 select-none border-r border-[#27272f] px-2 py-1 text-right ${
                                  line.type === "add"
                                    ? "text-emerald-400/80"
                                    : "text-zinc-600"
                                }`}
                              >
                                {line.newLine}
                              </span>
                              <span
                                className={`w-7 shrink-0 select-none px-2 py-1 text-center font-bold ${
                                  line.type === "add"
                                    ? "text-emerald-400"
                                    : line.type === "remove"
                                      ? "text-rose-400"
                                      : "text-zinc-700"
                                }`}
                              >
                                {line.type === "add"
                                  ? "+"
                                  : line.type === "remove"
                                    ? "-"
                                    : " "}
                              </span>
                              <code className="whitespace-pre px-2 py-1">
                                {renderHighlightedCode(line.content, line.type)}
                              </code>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </section>

                {/* Human review actions */}
                <section className="dashboard-card rounded-xl border border-[#27272f] bg-[#111114] p-5">
                  <div className="flex items-center gap-2">
                    <ShieldCheck size={18} className="text-violet-400" />
                    <h3 className="font-semibold text-white">Human Review Decision</h3>
                  </div>

                  <p className="mt-2 text-xs leading-5 text-zinc-500">
                    Inspect the unified diff and AI findings before approving.
                    Approving resumes the workflow and queues sandbox execution.
                  </p>

                  <div className="mt-4 flex flex-wrap gap-2">
                    <button
                      onClick={() => submitDecision("approve")}
                      disabled={submitting || selectedReview.status !== "Pending"}
                      className="flex items-center gap-2 rounded-lg bg-green-600 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-green-500 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {submitting ? (
                        <Loader2 size={16} className="animate-spin" />
                      ) : (
                        <Check size={16} />
                      )}
                      Approve & Execute
                    </button>

                    <button
                      onClick={() => submitDecision("reject")}
                      disabled={submitting || selectedReview.status !== "Pending"}
                      className="flex items-center gap-2 rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-2.5 text-sm font-medium text-red-300 transition hover:bg-red-500/20 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <XCircle size={16} />
                      Reject
                    </button>
                  </div>

                  {selectedReview.status !== "Pending" && (
                    <p className="mt-3 text-xs text-zinc-400">
                      This patch has already been marked as{" "}
                      <span className="font-medium text-white">
                        {selectedReview.status}
                      </span>
                      .
                    </p>
                  )}
                </section>
              </>
            ) : (
              <div className="dashboard-card flex min-h-96 flex-col items-center justify-center rounded-xl border border-[#27272f] bg-[#111114] p-8 text-center">
                <Search size={30} className="text-zinc-600" />
                <h3 className="mt-4 font-medium text-white">No review selected</h3>
                <p className="mt-1 text-sm text-zinc-500">
                  {loading
                    ? "Loading pending code reviews..."
                    : "Choose a review from the queue to inspect its diff and findings."}
                </p>
              </div>
            )}
          </div>
        </div>

        {/* Footer note */}
        <div className="flex items-start gap-2 rounded-lg border border-[#27272f] bg-[#111114] p-4 text-xs leading-5 text-zinc-500">
          <Activity size={16} className="mt-0.5 shrink-0 text-violet-400" />
          <p>
            Connected to ForgeAI approval queue. Approving a pending patch records
            your reviewer decision and resumes the LangGraph workflow.
          </p>
        </div>
      </div>
    </DashboardLayout>
  );
}

function SummaryCard({
  label,
  value,
  detail,
  icon,
  accent = "text-zinc-300",
}: {
  label: string;
  value: string;
  detail: string;
  icon: React.ReactNode;
  accent?: string;
}) {
  return (
    <div className="dashboard-card rounded-xl border border-[#27272f] bg-[#111114] p-5">
      <div className="flex items-center justify-between">
        <span className="text-sm text-zinc-400">{label}</span>
        <span className={accent}>{icon}</span>
      </div>
      <div className="mt-3 text-2xl font-semibold text-white">{value}</div>
      <p className="mt-1 text-xs text-zinc-600">{detail}</p>
    </div>
  );
}

function Metric({
  label,
  value,
  green,
  red,
}: {
  label: string;
  value: string | number;
  green?: boolean;
  red?: boolean;
}) {
  return (
    <div>
      <p className="text-xs text-zinc-500">{label}</p>
      <p
        className={`mt-1 text-lg font-semibold ${
          green ? "text-emerald-400" : red ? "text-rose-400" : "text-white"
        }`}
      >
        {value}
      </p>
    </div>
  );
}