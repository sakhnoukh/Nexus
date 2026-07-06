interface DragHandleProps {
  onMouseDown: (e: React.MouseEvent) => void;
  side?: "left" | "right";
}

export default function DragHandle({ onMouseDown, side = "right" }: DragHandleProps) {
  return (
    <div
      onMouseDown={onMouseDown}
      className="w-1 flex-shrink-0 bg-zinc-800 hover:bg-cyan-600 cursor-col-resize transition-colors"
      style={{ [side === "left" ? "borderRight" : "borderLeft"]: "1px solid transparent" }}
    />
  );
}
