import * as React from "react";
import { motion } from "motion/react";
import { cn } from "../../lib/utils";

export interface BlurFadeProps {
  children: React.ReactNode;
  delay?: number;
  duration?: number;
  yOffset?: number;
  className?: string;
}

export function BlurFade({
  children,
  delay = 0,
  duration = 0.22,
  yOffset = 6,
  className,
}: BlurFadeProps) {
  return (
    <motion.div
      initial={{ opacity: 0.92, y: yOffset, filter: "blur(2px)" }}
      animate={{ opacity: 1, y: 0, filter: "blur(0px)" }}
      transition={{ duration, delay, ease: [0.22, 1, 0.36, 1] }}
      className={cn(className)}
    >
      {children}
    </motion.div>
  );
}
