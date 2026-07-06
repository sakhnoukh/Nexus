import { useState, useCallback } from "react";

interface ResizablePanelsOptions {
  defaultLeftWidth?: number;
  defaultRightWidth?: number;
  minLeftWidth?: number;
  maxLeftWidth?: number;
  minRightWidth?: number;
  maxRightWidth?: number;
}

export function useResizablePanels({
  defaultLeftWidth = 256,
  defaultRightWidth = 320,
  minLeftWidth = 180,
  maxLeftWidth = 480,
  minRightWidth = 280,
  maxRightWidth = 700,
}: ResizablePanelsOptions = {}) {
  const [leftWidth, setLeftWidth] = useState(defaultLeftWidth);
  const [rightWidth, setRightWidth] = useState(defaultRightWidth);
  const [leftCollapsed, setLeftCollapsed] = useState(false);

  const toggleLeftSidebar = useCallback(() => {
    setLeftCollapsed((prev) => !prev);
  }, []);

  const startLeftResize = useCallback(
    (e: React.MouseEvent) => {
      e.preventDefault();
      const startX = e.clientX;
      const startWidth = leftWidth;
      const onMove = (ev: MouseEvent) => {
        const delta = ev.clientX - startX;
        setLeftWidth(Math.min(maxLeftWidth, Math.max(minLeftWidth, startWidth + delta)));
      };
      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
      };
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";
    },
    [leftWidth, minLeftWidth, maxLeftWidth]
  );

  const startRightResize = useCallback(
    (e: React.MouseEvent) => {
      e.preventDefault();
      const startX = e.clientX;
      const startWidth = rightWidth;
      const onMove = (ev: MouseEvent) => {
        const delta = startX - ev.clientX;
        setRightWidth(Math.min(maxRightWidth, Math.max(minRightWidth, startWidth + delta)));
      };
      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
      };
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";
    },
    [rightWidth, minRightWidth, maxRightWidth]
  );

  return {
    leftWidth,
    rightWidth,
    leftCollapsed,
    toggleLeftSidebar,
    setLeftCollapsed,
    startLeftResize,
    startRightResize,
  };
}
