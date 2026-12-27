import { cn } from "../../lib/utils";

export interface SwitchProps {
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  id?: string;
  "aria-label"?: string;
  className?: string;
}

export function Switch({
  checked,
  onCheckedChange,
  disabled = false,
  id,
  "aria-label": ariaLabel,
  className,
}: SwitchProps) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        "relative inline-flex h-6 w-11 shrink-0 items-center rounded-none border transition-colors duration-150 ease-out disabled:cursor-not-allowed disabled:opacity-45",
        "before:absolute before:-inset-y-2.5 before:-inset-x-1 before:content-['']",
        checked
          ? "border-[var(--border-frame)] bg-ink"
          : "border-[var(--border-frame)] bg-surface-muted",
        className,
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          "pointer-events-none inline-block h-4 w-4 rounded-none transition-transform duration-150 ease-out",
          checked ? "translate-x-[22px] bg-canvas" : "translate-x-[3px] bg-ink-muted",
        )}
      />
    </button>
  );
}
