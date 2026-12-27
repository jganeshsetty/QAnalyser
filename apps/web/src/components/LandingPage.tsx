import type { HealthResponse } from "../lib/api";
import type { ThemePreference } from "../lib/theme";
import { HeroSection } from "./landing/HeroSection";
import { HowItWorksSection } from "./landing/HowItWorksSection";
import { WhatItFixesSection } from "./landing/WhatItFixesSection";
import { IntegrationsMarqueeSection } from "./landing/IntegrationsMarqueeSection";
import { GuardrailsSection } from "./landing/GuardrailsSection";
import { CostEstimatorSection } from "./landing/CostEstimatorSection";
import { FaqAndFooterSection } from "./landing/FaqAndFooterSection";

export interface LandingPageProps {
  theme: ThemePreference;
  health: HealthResponse | null;
  healthError: string | null;
  latestJobId?: string | null;
  onOpenWorkspace: () => void;
  hasSavedJobs: boolean;
  onOpenHistory: () => void;
}

export function LandingPage({
  theme,
  health,
  healthError,
  onOpenWorkspace,
  hasSavedJobs,
  onOpenHistory,
}: LandingPageProps) {
  const jumpToHowItWorks = () => {
    document.getElementById("how-it-works")?.scrollIntoView({ behavior: "smooth" });
  };

  return (
    <div className="w-full overflow-x-clip">
      <HeroSection
        theme={theme}
        onOpenWorkspace={onOpenWorkspace}
        onJumpToHowItWorks={jumpToHowItWorks}
        hasSavedJobs={hasSavedJobs}
        onOpenHistory={onOpenHistory}
      />
      <HowItWorksSection onOpenWorkspace={onOpenWorkspace} />
      <WhatItFixesSection onOpenWorkspace={onOpenWorkspace} />
      <IntegrationsMarqueeSection onOpenWorkspace={onOpenWorkspace} />
      <GuardrailsSection />
      <CostEstimatorSection onOpenWorkspace={onOpenWorkspace} />
      <FaqAndFooterSection
        health={health}
        healthError={healthError}
        onOpenWorkspace={onOpenWorkspace}
        onOpenHistory={onOpenHistory}
      />
    </div>
  );
}
