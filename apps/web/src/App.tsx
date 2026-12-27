import * as React from "react";
import { MotionConfig } from "motion/react";
import type {
  CleaningRule,
  JobDetailResponse,
  JobEvent,
  JobMode,
  JobSummary,
} from "@qanalysis/contracts";
import { ArrowLeft, BarChart3, CheckCircle2, FileCheck2 } from "lucide-react";
import {
  approveRecipe,
  cancelJob,
  createJob,
  getHealth,
  getJobDetail,
  getStoredToken,
  loadStoredCredentials,
  lookupJobs,
  removeStoredCredential,
  saveStoredCredential,
  type HealthResponse,
  type StoredJobCredential,
} from "./lib/api";
import {
  MultipartUploadManager,
  type SelectedLocalFile,
  type SkippedLocalFile,
  type UploadPoolSnapshot,
} from "./lib/uploader";
import {
  inspectLocalFilePreview,
  type BrowserFilePreview,
} from "./lib/browserPreview";
import {
  applyPreflightPresetsToRules,
  loadLastGoal,
  loadPreflightPreferences,
  saveLastGoal,
  savePreflightPreferences,
  type PreflightPreferences,
} from "./lib/preflightPresets";
import { detectActiveLearnTopicId } from "./lib/roadmapBuilder";
import { applyTheme, readCurrentTheme, type ThemePreference } from "./lib/theme";
import { Layout } from "./components/Layout";
import { LandingPage } from "./components/LandingPage";
import { UploadDropzone } from "./components/UploadDropzone";
import { UploadQueue } from "./components/UploadQueue";
import { PreflightIntakePanel } from "./components/PreflightIntakePanel";
import { PipelineTracker } from "./components/PipelineTracker";
import { LearnConceptPanel } from "./components/LearnConceptPanel";
import { ColumnHealthPanel } from "./components/ColumnHealthPanel";
import { RecipeReviewPanel } from "./components/RecipeReviewPanel";
import { AuditReportView } from "./components/AuditReportView";
import { JobsHistoryDrawer } from "./components/JobsHistoryDrawer";
import { Button } from "./components/ui/button";
import { Sheet } from "./components/ui/sheet";
import { Skeleton } from "./components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./components/ui/tabs";
import { BlurFade } from "./components/ui/blur-fade";

type ViewMode = "landing" | "upload" | "job";
type DetailTab = "report" | "recipe" | "health";

const ACTIVE_POLL_INTERVAL_MS = 1000;

function isTerminalStatus(status: JobSummary["status"]): boolean {
  return (
    status === "completed" ||
    status === "failed" ||
    status === "cancelled" ||
    status === "expired"
  );
}

function mergeEvents(existing: JobEvent[], incoming: JobEvent[]): JobEvent[] {
  if (incoming.length === 0) return existing;
  const byId = new Map<number, JobEvent>();
  for (const ev of existing) byId.set(ev.id, ev);
  for (const ev of incoming) byId.set(ev.id, ev);
  return Array.from(byId.values()).sort((a, b) => a.id - b.id);
}

function defaultPrefs(): PreflightPreferences {
  return {
    goal: loadLastGoal(),
    outlierPolicy: "flag_only",
    columnRenames: {},
    savedAt: new Date().toISOString(),
  };
}

export function resolveRouteFromPath(pathname: string): {
  view: ViewMode;
  jobId: string | null;
} {
  const match = pathname.match(/^\/jobs\/([^/]+)$/);
  if (match && match[1]) {
    return { view: "job", jobId: decodeURIComponent(match[1]) };
  }
  if (pathname === "/workspace" || pathname === "/workspace/") {
    return { view: "upload", jobId: null };
  }
  return { view: "landing", jobId: null };
}

export function App() {
  const [theme, setTheme] = React.useState<ThemePreference>(() =>
    readCurrentTheme(),
  );
  const [health, setHealth] = React.useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = React.useState<string | null>(null);

  // History drawer state
  const [credentials, setCredentials] = React.useState<StoredJobCredential[]>(
    () => loadStoredCredentials(),
  );
  const [historyOpen, setHistoryOpen] = React.useState(false);
  const [historyJobs, setHistoryJobs] = React.useState<JobSummary[]>([]);
  const [historyLoading, setHistoryLoading] = React.useState(false);
  const [historyError, setHistoryError] = React.useState<string | null>(null);

  // Routing & upload composer state
  const [view, setView] = React.useState<ViewMode>("landing");
  const [datasetName, setDatasetName] = React.useState("");
  const [jobMode, setJobMode] = React.useState<JobMode>("review_rules");
  const [selectedFiles, setSelectedFiles] = React.useState<SelectedLocalFile[]>([]);
  const [skippedFiles, setSkippedFiles] = React.useState<SkippedLocalFile[]>([]);
  const [localPreviews, setLocalPreviews] = React.useState<BrowserFilePreview[]>([]);
  const [preflightPrefs, setPreflightPrefs] = React.useState<PreflightPreferences>(
    () => defaultPrefs(),
  );
  const [activeJobPreviews, setActiveJobPreviews] = React.useState<BrowserFilePreview[]>([]);
  const [submitting, setSubmitting] = React.useState(false);
  const [submitError, setSubmitError] = React.useState<string | null>(null);

  // Active job & uploader state
  const [activeJobId, setActiveJobId] = React.useState<string | null>(null);
  const [activeJobToken, setActiveJobToken] = React.useState<string | null>(null);
  const [jobDetail, setJobDetail] = React.useState<JobDetailResponse | null>(null);
  const [jobEvents, setJobEvents] = React.useState<JobEvent[]>([]);
  const [loadingJob, setLoadingJob] = React.useState(false);
  const [jobLoadError, setJobLoadError] = React.useState<string | null>(null);
  const [isPolling, setIsPolling] = React.useState(false);
  const [uploadSnapshot, setUploadSnapshot] =
    React.useState<UploadPoolSnapshot | null>(null);

  // Recipe review & tab state
  const [activeTab, setActiveTab] = React.useState<DetailTab>("health");
  const [draftRules, setDraftRules] = React.useState<CleaningRule[]>([]);
  const [approving, setApproving] = React.useState(false);
  const [approveError, setApproveError] = React.useState<string | null>(null);
  const [cancelling, setCancelling] = React.useState(false);

  // Study rail & mobile sheet state ("Learn While It Runs")
  const [studyOpenDesktop, setStudyOpenDesktop] = React.useState(true);
  const [studySheetMobileOpen, setStudySheetMobileOpen] = React.useState(false);
  const [followLiveStudy, setFollowLiveStudy] = React.useState(true);
  const [manualTopicId, setManualTopicId] = React.useState("upload_streaming");

  const uploaderRef = React.useRef<MultipartUploadManager | null>(null);
  const lastEventIdRef = React.useRef<number>(0);
  const seededRecipeShaRef = React.useRef<string | null>(null);
  const lastAutoTabStatusRef = React.useRef<string | null>(null);
  const preflightPrefsRef = React.useRef<PreflightPreferences>(preflightPrefs);
  preflightPrefsRef.current = preflightPrefs;

  const handleToggleTheme = React.useCallback(() => {
    setTheme((prev) => {
      const next = prev === "dark" ? "light" : "dark";
      applyTheme(next);
      return next;
    });
  }, []);

  const navigateTo = React.useCallback((path: string) => {
    if (typeof window !== "undefined" && window.location.pathname !== path) {
      window.history.pushState({}, "", path);
    }
  }, []);

  // Sync routes (/, /workspace, /jobs/:id) on initial load & browser back/forward.
  React.useEffect(() => {
    const syncFromLocation = () => {
      const resolved = resolveRouteFromPath(window.location.pathname);
      if (resolved.view !== "job" || !resolved.jobId) {
        setView(resolved.view);
        return;
      }
      const routeJobId = resolved.jobId;
      const token = getStoredToken(routeJobId);
      if (!token) {
        setActiveJobId(routeJobId);
        setActiveJobToken(null);
        setJobDetail(null);
        setJobEvents([]);
        setLoadingJob(false);
        setJobLoadError(
          "This job session token is not stored in this browser or has expired (12h retention).",
        );
        setView("job");
        return;
      }
      const storedPrefs = loadPreflightPreferences(routeJobId);
      if (storedPrefs) setPreflightPrefs(storedPrefs);
      setActiveJobId(routeJobId);
      setActiveJobToken(token);
      setJobLoadError(null);
      setLoadingJob(true);
      setView("job");
    };

    syncFromLocation();
    window.addEventListener("popstate", syncFromLocation);
    return () => window.removeEventListener("popstate", syncFromLocation);
  }, []);

  // Initial health check
  React.useEffect(() => {
    const controller = new AbortController();
    getHealth(controller.signal)
      .then((res) => {
        setHealth(res);
        setHealthError(null);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setHealthError(
          err instanceof Error
            ? err.message
            : "Unable to verify cloud edge status.",
        );
      });
    return () => controller.abort();
  }, []);

  const refreshHistory = React.useCallback(
    async (credsOverride?: StoredJobCredential[]) => {
      const list = credsOverride ?? credentials;
      if (list.length === 0) {
        setHistoryJobs([]);
        setHistoryError(null);
        return;
      }
      setHistoryLoading(true);
      setHistoryError(null);
      try {
        const res = await lookupJobs(
          list.map((c) => ({ jobId: c.jobId, jobToken: c.jobToken })),
        );
        setHistoryJobs(res.jobs);
      } catch (err) {
        setHistoryError(
          err instanceof Error ? err.message : "Failed to load job history.",
        );
      } finally {
        setHistoryLoading(false);
      }
    },
    [credentials],
  );

  React.useEffect(() => {
    if (historyOpen) {
      void refreshHistory();
    }
  }, [historyOpen, refreshHistory]);

  const applyJobDetailUpdate = React.useCallback(
    (detail: JobDetailResponse) => {
      setJobDetail(detail);
      setJobLoadError(null);
      lastEventIdRef.current = Math.max(
        lastEventIdRef.current,
        detail.lastEventId,
      );
      setJobEvents((prev) => mergeEvents(prev, detail.events));

      if (
        detail.recipe &&
        seededRecipeShaRef.current !== detail.recipe.recipeSha256
      ) {
        seededRecipeShaRef.current = detail.recipe.recipeSha256;
        const baseRules = detail.recipe.recipe.rules.map((r) => ({ ...r }));
        const stored = loadPreflightPreferences(detail.job.id) ?? preflightPrefsRef.current;
        if (detail.job.status === "awaiting_review" && !detail.recipe.approved) {
          setDraftRules(applyPreflightPresetsToRules(baseRules, stored));
        } else {
          setDraftRules(baseRules);
        }
      }

      if (lastAutoTabStatusRef.current !== detail.job.status) {
        if (detail.job.status === "completed" && detail.audit) {
          lastAutoTabStatusRef.current = detail.job.status;
          setActiveTab("report");
          setStudyOpenDesktop(false);
        } else if (
          detail.job.status === "awaiting_review" &&
          detail.recipe
        ) {
          lastAutoTabStatusRef.current = detail.job.status;
          setActiveTab("recipe");
        } else if (detail.fingerprint && lastAutoTabStatusRef.current === null) {
          lastAutoTabStatusRef.current = detail.job.status;
          setActiveTab("health");
        }
      }
    },
    [],
  );

  // Incremental job polling (1s interval while active, paused when tab hidden)
  React.useEffect(() => {
    if (view !== "job" || !activeJobId || !activeJobToken) {
      setIsPolling(false);
      return;
    }

    const currentStatus = jobDetail?.job.status;
    if (currentStatus && isTerminalStatus(currentStatus)) {
      setIsPolling(false);
      return;
    }

    let cancelled = false;
    let inFlightController: AbortController | null = null;
    setIsPolling(true);

    const pollOnce = async () => {
      if (document.hidden) return;
      inFlightController?.abort();
      const controller = new AbortController();
      inFlightController = controller;
      try {
        const detail = await getJobDetail(
          activeJobId,
          activeJobToken,
          lastEventIdRef.current,
          controller.signal,
        );
        if (cancelled) return;
        applyJobDetailUpdate(detail);
        if (isTerminalStatus(detail.job.status)) {
          setIsPolling(false);
          window.clearInterval(timer);
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof DOMException && err.name === "AbortError") return;
        setJobLoadError(
          err instanceof Error
            ? err.message
            : "Lost connection while polling job status.",
        );
      } finally {
        if (!cancelled) setLoadingJob(false);
      }
    };

    const timer = window.setInterval(() => {
      void pollOnce();
    }, ACTIVE_POLL_INTERVAL_MS);

    void pollOnce();

    return () => {
      cancelled = true;
      inFlightController?.abort();
      window.clearInterval(timer);
      setIsPolling(false);
    };
  }, [
    view,
    activeJobId,
    activeJobToken,
    jobDetail?.job.status,
    applyJobDetailUpdate,
  ]);

  const handleUpdatePrefs = React.useCallback(
    (next: PreflightPreferences) => {
      setPreflightPrefs(next);
      saveLastGoal(next.goal);
      if (activeJobId && view === "job") {
        savePreflightPreferences(activeJobId, next);
      }
    },
    [activeJobId, view],
  );

  // Instant 256 KB head-slice preview whenever user stages files
  const handleAddSelection = React.useCallback(
    (
      files: SelectedLocalFile[],
      skipped: SkippedLocalFile[],
      inferredName?: string,
    ) => {
      if (files.length > 0) {
        setSelectedFiles((prev) => [...prev, ...files]);
        void Promise.all(
          files.slice(0, 6).map((f) => inspectLocalFilePreview(f.file, f.fileFormat)),
        ).then((newPreviews) => {
          setLocalPreviews((prev) => [...prev, ...newPreviews].slice(0, 12));
        });
      }
      if (skipped.length > 0) {
        setSkippedFiles((prev) => [...prev, ...skipped]);
      }
      if (inferredName) {
        setDatasetName((prev) => (prev.trim() ? prev : inferredName));
      }
      setSubmitError(null);
    },
    [],
  );

  const handleRemoveFile = React.useCallback((id: string) => {
    setSelectedFiles((prev) => {
      const removed = prev.find((f) => f.id === id);
      if (removed) {
        setLocalPreviews((pp) => pp.filter((p) => p.fileName !== removed.fileName));
      }
      return prev.filter((f) => f.id !== id);
    });
  }, []);

  const handleClearFiles = React.useCallback(() => {
    setSelectedFiles([]);
    setSkippedFiles([]);
    setLocalPreviews([]);
    setSubmitError(null);
  }, []);

  const goToLanding = React.useCallback(() => {
    setView("landing");
    navigateTo("/");
  }, [navigateTo]);

  const resetToUploadView = React.useCallback(() => {
    setView("upload");
    setActiveJobId(null);
    setActiveJobToken(null);
    setJobDetail(null);
    setJobEvents([]);
    setJobLoadError(null);
    setUploadSnapshot(null);
    setActiveJobPreviews([]);
    setApproveError(null);
    setFollowLiveStudy(true);
    setStudyOpenDesktop(true);
    lastEventIdRef.current = 0;
    seededRecipeShaRef.current = null;
    lastAutoTabStatusRef.current = null;
    navigateTo("/workspace");
  }, [navigateTo]);

  const handleSubmitUpload = async () => {
    const trimmedName = datasetName.trim();
    if (!trimmedName || selectedFiles.length === 0 || submitting) return;

    setSubmitting(true);
    setSubmitError(null);

    try {
      const response = await createJob({
        datasetName: trimmedName,
        mode: jobMode,
        files: selectedFiles.map((f) => ({
          relativePath: f.relativePath,
          sizeBytes: f.sizeBytes,
          contentType: f.contentType,
        })),
      });

      savePreflightPreferences(response.job.id, preflightPrefs);
      saveLastGoal(preflightPrefs.goal);

      const updatedCreds = saveStoredCredential({
        jobId: response.job.id,
        jobToken: response.jobToken,
        datasetName: response.job.datasetName,
        createdAt: response.job.createdAt,
      });
      setCredentials(updatedCreds);

      lastEventIdRef.current = 0;
      seededRecipeShaRef.current = null;
      lastAutoTabStatusRef.current = null;
      setJobEvents([]);
      setJobLoadError(null);
      setApproveError(null);
      setActiveTab("health");
      setFollowLiveStudy(true);
      setStudyOpenDesktop(true);
      setActiveJobPreviews(localPreviews);
      setActiveJobId(response.job.id);
      setActiveJobToken(response.jobToken);
      setJobDetail({
        job: response.job,
        files: response.files,
        fingerprint: null,
        recipe: null,
        audit: null,
        events: [],
        lastEventId: 0,
      });
      setView("job");
      navigateTo(`/jobs/${encodeURIComponent(response.job.id)}`);

      const filesToUpload = [...selectedFiles];
      setSelectedFiles([]);
      setSkippedFiles([]);
      setLocalPreviews([]);
      setDatasetName("");

      const manager = new MultipartUploadManager({
        jobId: response.job.id,
        jobToken: response.jobToken,
        localFiles: filesToUpload,
        manifestFiles: response.files,
        onSnapshot: (snap) => setUploadSnapshot(snap),
        onJobUpdated: (job) => {
          setJobDetail((prev) => (prev ? { ...prev, job } : prev));
        },
      });
      uploaderRef.current = manager;
      setUploadSnapshot(manager.getSnapshot());
      void manager.start();
    } catch (err) {
      setSubmitError(
        err instanceof Error ? err.message : "Failed to create job.",
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleOpenHistoryJob = React.useCallback(
    (jobId: string) => {
      const token = getStoredToken(jobId);
      if (!token) return;
      uploaderRef.current = null;
      setUploadSnapshot(null);
      setActiveJobPreviews([]);
      const storedPrefs = loadPreflightPreferences(jobId);
      if (storedPrefs) setPreflightPrefs(storedPrefs);
      lastEventIdRef.current = 0;
      seededRecipeShaRef.current = null;
      lastAutoTabStatusRef.current = null;
      setJobEvents([]);
      setJobDetail(null);
      setJobLoadError(null);
      setApproveError(null);
      setLoadingJob(true);
      setActiveJobId(jobId);
      setActiveJobToken(token);
      setView("job");
      setHistoryOpen(false);
      navigateTo(`/jobs/${encodeURIComponent(jobId)}`);
    },
    [navigateTo],
  );

  const handleDeleteJob = React.useCallback(
    async (jobId: string) => {
      const token = getStoredToken(jobId);
      if (activeJobId === jobId && uploaderRef.current) {
        uploaderRef.current.cancelAll();
      }
      if (token) {
        try {
          await cancelJob(jobId, token);
        } catch {
          // Proceed with clearing local vault entry even if already expired/purged.
        }
      }
      const next = removeStoredCredential(jobId);
      setCredentials(next);
      setHistoryJobs((prev) => prev.filter((j) => j.id !== jobId));
      if (activeJobId === jobId) {
        resetToUploadView();
      }
    },
    [activeJobId, resetToUploadView],
  );

  const handleCancelActiveJob = React.useCallback(async () => {
    if (!activeJobId || !activeJobToken || cancelling) return;
    setCancelling(true);
    try {
      uploaderRef.current?.cancelAll();
      await cancelJob(activeJobId, activeJobToken);
      const detail = await getJobDetail(
        activeJobId,
        activeJobToken,
        lastEventIdRef.current,
      );
      applyJobDetailUpdate(detail);
    } catch (err) {
      setJobLoadError(
        err instanceof Error ? err.message : "Failed to cancel job.",
      );
    } finally {
      setCancelling(false);
    }
  }, [activeJobId, activeJobToken, cancelling, applyJobDetailUpdate]);

  const handleApproveRecipe = React.useCallback(async () => {
    if (!activeJobId || !activeJobToken || approving) return;
    setApproving(true);
    setApproveError(null);
    try {
      const res = await approveRecipe(activeJobId, activeJobToken, {
        rules: draftRules,
      });
      setJobDetail((prev) =>
        prev
          ? {
              ...prev,
              job: res.job,
              recipe: prev.recipe
                ? { ...prev.recipe, approved: true }
                : prev.recipe,
            }
          : prev,
      );
    } catch (err) {
      setApproveError(
        err instanceof Error ? err.message : "Failed to approve recipe.",
      );
    } finally {
      setApproving(false);
    }
  }, [activeJobId, activeJobToken, approving, draftRules]);

  const handleStudyTopic = React.useCallback((topicId: string) => {
    setManualTopicId(topicId);
    setFollowLiveStudy(false);
    if (typeof window !== "undefined" && window.innerWidth < 1024) {
      setStudySheetMobileOpen(true);
    } else {
      setStudyOpenDesktop(true);
    }
  }, []);

  const handleToggleStudy = React.useCallback(() => {
    if (typeof window !== "undefined" && window.innerWidth < 1024) {
      setStudySheetMobileOpen((v) => !v);
    } else {
      setStudyOpenDesktop((v) => !v);
    }
  }, []);

  const liveTopicId = React.useMemo(() => {
    if (!jobDetail) return "upload_streaming";
    return detectActiveLearnTopicId(jobDetail.job, jobEvents);
  }, [jobDetail, jobEvents]);

  const showUploadQueue =
    uploadSnapshot !== null &&
    (uploadSnapshot.isRunning ||
      !uploadSnapshot.allCompleted ||
      jobDetail?.job.status === "created" ||
      jobDetail?.job.status === "uploading");

  const showActiveIntake =
    view === "job" &&
    activeJobPreviews.length > 0 &&
    (jobDetail?.job.status === "created" ||
      jobDetail?.job.status === "uploading" ||
      jobDetail?.job.status === "profiling");

  const hasReport = Boolean(jobDetail?.audit);
  const hasRecipe = Boolean(jobDetail?.recipe);
  const hasFingerprint = Boolean(jobDetail?.fingerprint);

  return (
    <MotionConfig reducedMotion="user">
      <Layout
        theme={theme}
        onToggleTheme={handleToggleTheme}
        historyCount={credentials.length}
        onOpenHistory={() => setHistoryOpen(true)}
        onGoHome={goToLanding}
        health={health}
        healthError={healthError}
        isLanding={view === "landing"}
        onOpenWorkspace={resetToUploadView}
        studyOpen={view === "job" ? studyOpenDesktop : false}
        onToggleStudy={view === "job" ? handleToggleStudy : undefined}
      >
        {view === "landing" ? (
          <LandingPage
            theme={theme}
            health={health}
            healthError={healthError}
            latestJobId={credentials[0]?.jobId ?? null}
            onOpenWorkspace={resetToUploadView}
            hasSavedJobs={credentials.length > 0}
            onOpenHistory={() => setHistoryOpen(true)}
          />
        ) : view === "upload" ? (
          <div className="space-y-6">
            <div className="border-b border-border pb-6 space-y-2">
              <p className="qa-eyebrow">Workspace · New Upload</p>
              <h1 className="text-[clamp(1.85rem,3.4vw,2.75rem)] font-light leading-[1.08] tracking-[-0.035em] text-ink">
                Upload &amp; clean your files
              </h1>
              <p className="max-w-2xl text-sm sm:text-base text-ink-muted">
                Choose a file or folder below. You will see column names right away, follow every cleaning step live, and download clean files plus an easy summary report. Files delete automatically after 12 hours.
              </p>
            </div>
            <div
              className={
                localPreviews.length > 0
                  ? "grid gap-6 xl:grid-cols-[minmax(0,1.05fr)_minmax(0,0.95fr)] items-start"
                  : "space-y-6"
              }
            >
              <UploadDropzone
                datasetName={datasetName}
                onDatasetNameChange={setDatasetName}
                mode={jobMode}
                onModeChange={setJobMode}
                selectedFiles={selectedFiles}
                skippedFiles={skippedFiles}
                onAddSelection={handleAddSelection}
                onRemoveFile={handleRemoveFile}
                onClearFiles={handleClearFiles}
                onSubmit={handleSubmitUpload}
                submitting={submitting}
                submitError={submitError}
                storageMode={health?.storageMode ?? null}
              />
              {localPreviews.length > 0 && (
                <PreflightIntakePanel
                  previews={localPreviews}
                  preferences={preflightPrefs}
                  onChangePreferences={handleUpdatePrefs}
                  reviewMode={jobMode === "review_rules"}
                />
              )}
            </div>
          </div>
        ) : (
          <BlurFade>
            <div className="space-y-6">
              <div className="no-print flex flex-wrap items-center justify-between gap-2 border-b border-border pb-4">
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={resetToUploadView}
                  className="-ml-2"
                >
                  <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
                  New dataset upload
                </Button>
                {activeJobId && (
                  <span className="font-mono text-[11px] uppercase tracking-[0.12em] text-ink-muted">
                    RUN-{activeJobId.slice(0, 4).toUpperCase()}
                  </span>
                )}
              </div>

              {jobLoadError && (
                <div
                  role="alert"
                  className="no-print border border-ink bg-ink px-4 py-3 font-mono text-xs text-canvas"
                >
                  {jobLoadError}
                </div>
              )}

              {loadingJob && !jobDetail ? (
                <div className="space-y-4">
                  <Skeleton className="h-44 w-full" />
                  <Skeleton className="h-64 w-full" />
                </div>
              ) : (
                <div
                  className={
                    studyOpenDesktop
                      ? "grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px] items-start"
                      : "space-y-6"
                  }
                >
                  <div className="space-y-6 min-w-0">
                    {showUploadQueue && uploadSnapshot && jobDetail && (
                      <UploadQueue
                        datasetName={jobDetail.job.datasetName}
                        snapshot={uploadSnapshot}
                        onRetryFile={(fileId) => {
                          void uploaderRef.current?.retryFile(fileId);
                        }}
                        onCancelFile={(fileId) => {
                          uploaderRef.current?.cancelFile(fileId);
                        }}
                        onCancelAll={() => {
                          uploaderRef.current?.cancelAll();
                        }}
                      />
                    )}

                    {showActiveIntake && jobDetail && (
                      <PreflightIntakePanel
                        previews={activeJobPreviews}
                        preferences={preflightPrefs}
                        onChangePreferences={handleUpdatePrefs}
                        reviewMode={jobDetail.job.mode === "review_rules"}
                        compact
                      />
                    )}

                    {jobDetail && (
                      <PipelineTracker
                        job={jobDetail.job}
                        events={jobEvents}
                        fingerprint={jobDetail.fingerprint}
                        rules={draftRules.length > 0 ? draftRules : jobDetail.recipe?.recipe.rules ?? null}
                        audit={jobDetail.audit}
                        isPolling={isPolling}
                        onCancelJob={() => {
                          void handleCancelActiveJob();
                        }}
                        cancelling={cancelling}
                        onStudyTopic={handleStudyTopic}
                      />
                    )}

                    {jobDetail && (hasReport || hasRecipe || hasFingerprint) && (
                      <Tabs
                        value={
                          (activeTab === "report" && hasReport) ||
                          (activeTab === "recipe" && hasRecipe) ||
                          (activeTab === "health" && hasFingerprint)
                            ? activeTab
                            : hasReport
                              ? "report"
                              : hasRecipe
                                ? "recipe"
                                : "health"
                        }
                        onValueChange={(next) => setActiveTab(next as DetailTab)}
                      >
                        <TabsList className="no-print">
                          {hasReport && (
                            <TabsTrigger value="report">
                              <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                              Compliance Report
                            </TabsTrigger>
                          )}
                          {hasRecipe && (
                            <TabsTrigger value="recipe">
                              <FileCheck2 className="h-4 w-4" aria-hidden="true" />
                              Recipe Review
                              {jobDetail.job.status === "awaiting_review" && (
                                <span className="h-1.5 w-1.5 bg-current animate-pulse" />
                              )}
                            </TabsTrigger>
                          )}
                          {hasFingerprint && (
                            <TabsTrigger value="health">
                              <BarChart3 className="h-4 w-4" aria-hidden="true" />
                              Column Health
                            </TabsTrigger>
                          )}
                        </TabsList>

                        {hasReport && jobDetail.audit && activeJobToken && (
                          <TabsContent value="report">
                            <AuditReportView
                              audit={jobDetail.audit}
                              jobToken={activeJobToken}
                              jobExpiresAt={jobDetail.job.expiresAt}
                              events={jobEvents}
                              onStudyTopic={handleStudyTopic}
                              onStartAnother={resetToUploadView}
                            />
                          </TabsContent>
                        )}

                        {hasRecipe && jobDetail.recipe && (
                          <TabsContent value="recipe">
                            <RecipeReviewPanel
                              recipe={jobDetail.recipe.recipe}
                              source={jobDetail.recipe.source}
                              llmModel={jobDetail.recipe.llmModel}
                              rules={draftRules}
                              estimatedRows={
                                jobDetail.fingerprint?.unifiedRowCount ??
                                jobDetail.job.rowsInput
                              }
                              inputBytes={jobDetail.job.totalBytes}
                              editable={
                                jobDetail.job.status === "awaiting_review" &&
                                !jobDetail.recipe.approved
                              }
                              onChangeRules={setDraftRules}
                              onApprove={() => {
                                void handleApproveRecipe();
                              }}
                              approving={approving}
                              approveError={approveError}
                              onStudyTopic={handleStudyTopic}
                            />
                          </TabsContent>
                        )}

                        {hasFingerprint && jobDetail.fingerprint && (
                          <TabsContent value="health">
                            <ColumnHealthPanel
                              fingerprint={jobDetail.fingerprint}
                            />
                          </TabsContent>
                        )}
                      </Tabs>
                    )}
                  </div>

                  {studyOpenDesktop && (
                    <aside className="hidden lg:block no-print" aria-label="Study guide">
                      <LearnConceptPanel
                        topicId={manualTopicId}
                        liveTopicId={liveTopicId}
                        followLive={followLiveStudy}
                        onToggleFollowLive={() => setFollowLiveStudy((v) => !v)}
                        onSelectTopic={(id) => {
                          setManualTopicId(id);
                          setFollowLiveStudy(false);
                        }}
                        onClose={() => setStudyOpenDesktop(false)}
                      />
                    </aside>
                  )}
                </div>
              )}
            </div>
          </BlurFade>
        )}

        {/* Mobile bottom sheet for Study Cards */}
        <Sheet
          open={studySheetMobileOpen}
          onClose={() => setStudySheetMobileOpen(false)}
          title="Learn While It Runs"
          description="Synthetic examples & official references — zero raw rows."
          side="bottom"
        >
          <LearnConceptPanel
            inSheet
            topicId={manualTopicId}
            liveTopicId={liveTopicId}
            followLive={followLiveStudy}
            onToggleFollowLive={() => setFollowLiveStudy((v) => !v)}
            onSelectTopic={(id) => {
              setManualTopicId(id);
              setFollowLiveStudy(false);
            }}
          />
        </Sheet>

        <JobsHistoryDrawer
          open={historyOpen}
          onClose={() => setHistoryOpen(false)}
          credentials={credentials}
          jobs={historyJobs}
          loading={historyLoading}
          error={historyError}
          activeJobId={activeJobId}
          onRefresh={() => {
            void refreshHistory();
          }}
          onSelectJob={handleOpenHistoryJob}
          onDeleteJob={(jobId) => {
            void handleDeleteJob(jobId);
          }}
        />
      </Layout>
    </MotionConfig>
  );
}

export default App;
