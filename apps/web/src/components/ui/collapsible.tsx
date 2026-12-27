import * as React from "react";
import { cn } from "../../lib/utils";

export interface CollapsibleProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children: React.ReactNode;
  className?: string;
}

interface CollapsibleCtx {
  open: boolean;
  toggle: () => void;
  contentId: string;
}

const Context = React.createContext<CollapsibleCtx | null>(null);

export function Collapsible({
  open,
  onOpenChange,
  children,
  className,
}: CollapsibleProps) {
  const contentId = React.useId();
  const toggle = React.useCallback(() => onOpenChange(!open), [open, onOpenChange]);
  return (
    <Context.Provider value={{ open, toggle, contentId }}>
      <div data-state={open ? "open" : "closed"} className={className}>
        {children}
      </div>
    </Context.Provider>
  );
}

export function CollapsibleTrigger({
  className,
  onClick,
  children,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  const ctx = React.useContext(Context);
  if (!ctx) throw new Error("CollapsibleTrigger must be used inside <Collapsible>");
  return (
    <button
      type="button"
      aria-expanded={ctx.open}
      aria-controls={ctx.contentId}
      onClick={(e) => {
        ctx.toggle();
        onClick?.(e);
      }}
      className={cn(className)}
      {...props}
    >
      {children}
    </button>
  );
}

export function CollapsibleContent({
  className,
  children,
}: {
  className?: string;
  children: React.ReactNode;
}) {
  const ctx = React.useContext(Context);
  if (!ctx) throw new Error("CollapsibleContent must be used inside <Collapsible>");
  if (!ctx.open) return null;
  return (
    <div id={ctx.contentId} className={cn(className)}>
      {children}
    </div>
  );
}
