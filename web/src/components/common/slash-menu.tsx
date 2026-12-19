import { cn } from "@/lib/utils"
import type { SlashCommandSpec } from "@/lib/slash-commands"

/**
 * 输入框上方的指令预选浮层。
 *
 * 纯展示组件：键盘导航与选中状态由 ``ChatComposer`` 持有，这里只负责渲染。
 */
export function SlashCommandMenu({
  commands,
  activeIndex,
  onHover,
  onSelect,
}: {
  commands: readonly SlashCommandSpec[]
  activeIndex: number
  onHover: (index: number) => void
  onSelect: (command: SlashCommandSpec) => void
}) {
  if (commands.length === 0) return null

  return (
    <div
      role="listbox"
      aria-label="指令预选"
      className="absolute bottom-full left-0 z-30 mb-3 w-full max-w-80 animate-rise overflow-hidden rounded-card border border-border bg-popover p-1 shadow-overlay"
    >
      {commands.map((command, index) => {
        const Icon = command.icon
        const active = index === activeIndex
        return (
          <button
            key={command.id}
            type="button"
            role="option"
            aria-selected={active}
            tabIndex={-1}
            onMouseEnter={() => onHover(index)}
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => onSelect(command)}
            className={cn(
              "flex w-full items-center gap-2.5 rounded-control px-2.5 py-2 text-left transition-colors duration-[140ms]",
              active ? "bg-accent/12 text-foreground" : "text-muted-foreground",
            )}
          >
            <span
              className={cn(
                "flex size-6 shrink-0 items-center justify-center rounded-full border",
                active
                  ? "border-accent/45 bg-accent/15 text-accent"
                  : "border-border bg-surface-soft",
              )}
            >
              <Icon className="size-3.5" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="flex items-baseline gap-2">
                <span className="text-body font-medium text-foreground">
                  {command.label}
                </span>
                <span className="truncate font-mono text-[11px] text-muted-foreground">
                  {command.name}
                </span>
              </span>
              <span className="mt-0.5 block truncate text-caption text-muted-foreground">
                {command.description}
              </span>
            </span>
          </button>
        )
      })}
    </div>
  )
}
