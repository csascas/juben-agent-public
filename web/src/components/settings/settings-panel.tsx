import {
  CheckCircle2,
  KeyRound,
  PlugZap,
  RefreshCw,
  Save,
  ServerCog,
  XCircle,
} from "lucide-react"
import { useEffect, useState } from "react"
import { Link } from "react-router-dom"

import { Collapsible } from "@/components/ui/collapsible"
import { ErrorState, InlineNotice, LoadingState } from "@/components/common/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Segmented } from "@/components/ui/segmented"
import { Slider } from "@/components/ui/slider"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import type { ConfigDetail, ConfigSaveRequest } from "@/lib/api-types"
import {
  describeError,
  useConfig,
  useConfigStatus,
  useContextCompactionSettings,
  useHealth,
  useModelList,
  useSaveConfig,
  useTestConfig,
  useUpdateContextCompactionSettings,
} from "@/lib/queries"
import { useTheme, type Theme } from "@/lib/theme"

const REASONING_LEVELS = ["low", "medium", "high", "xhigh", "max"] as const
const REASONING_LABELS: Record<string, string> = {
  low: "低 · 最快",
  medium: "中",
  high: "高 · 默认",
  xhigh: "很高",
  max: "最高 · 最慢最贵",
}

const PLAYER_REASONING_OPTIONS = [
  { value: "low", label: "低 · 推荐默认（更快更省）" },
  { value: "medium", label: "中" },
  { value: "high", label: "高" },
  { value: "xhigh", label: "很高" },
  { value: "max", label: "最高" },
  { value: "inherit", label: "跟随主模型设置" },
] as const

const DIALECT_OPTIONS = [
  { value: "auto", label: "自动识别（推荐）" },
  { value: "deepseek", label: "DeepSeek" },
  { value: "openai", label: "OpenAI" },
  { value: "compatible", label: "通用 OpenAI 兼容" },
] as const

interface FormState {
  api_key: string
  model: string
  base_url: string
  beta_base_url: string
  api_dialect: string
  thinking: string
  reasoning_effort: string
  temperature: string
  max_tokens: string
  auto_compress_token_limit: string
  top_p: string
  system_prompt: string
  player_model: string
  player_base_url: string
  player_api_key: string
  player_api_dialect: string
  player_thinking: string
  player_reasoning_effort: string
  utility_model: string
  utility_base_url: string
  utility_api_key: string
  utility_api_dialect: string
}

const EMPTY_FORM: FormState = {
  api_key: "",
  model: "",
  base_url: "https://api.deepseek.com",
  beta_base_url: "https://api.deepseek.com/beta",
  api_dialect: "auto",
  thinking: "enabled",
  reasoning_effort: "high",
  temperature: "0.7",
  max_tokens: "2048",
  auto_compress_token_limit: "0",
  top_p: "1",
  system_prompt: "",
  player_model: "",
  player_base_url: "",
  player_api_key: "",
  player_api_dialect: "",
  player_thinking: "",
  player_reasoning_effort: "low",
  utility_model: "",
  utility_base_url: "",
  utility_api_key: "",
  utility_api_dialect: "",
}

function toForm(detail: ConfigDetail): FormState {
  return {
    api_key: "",
    model: detail.model,
    base_url: detail.base_url,
    beta_base_url: detail.beta_base_url,
    api_dialect: detail.api_dialect || "auto",
    thinking: detail.thinking || "enabled",
    reasoning_effort: detail.reasoning_effort || "high",
    temperature: String(detail.temperature ?? 0.7),
    max_tokens: String(detail.max_tokens ?? 2048),
    auto_compress_token_limit: "0",
    top_p: String(detail.top_p ?? 1),
    system_prompt: detail.system_prompt ?? "",
    player_model: detail.player_model ?? "",
    player_base_url: detail.player_base_url ?? "",
    player_api_key: "",
    player_api_dialect: detail.player_api_dialect ?? "",
    player_thinking: detail.player_thinking ?? "",
    player_reasoning_effort: detail.player_reasoning_effort || "low",
    utility_model: detail.utility_model ?? "",
    utility_base_url: detail.utility_base_url ?? "",
    utility_api_key: "",
    utility_api_dialect: detail.utility_api_dialect ?? "",
  }
}

/** 模型配置与系统设置（设计稿 P7 的内容，抽屉 / 独立页共用）。 */
export function SettingsPanel({
  onSaved,
  sessionId,
  roomId,
}: {
  onSaved?: () => void
  sessionId?: string
  roomId?: string
}) {
  const config = useConfig()
  const status = useConfigStatus()
  const health = useHealth()
  const save = useSaveConfig()
  const compaction = useContextCompactionSettings(sessionId, roomId)
  const updateCompaction = useUpdateContextCompactionSettings(sessionId, roomId)
  const models = useModelList()
  const testConfig = useTestConfig()
  const { theme, setTheme } = useTheme()

  const [form, setForm] = useState<FormState>(EMPTY_FORM)
  const [flash, setFlash] = useState<string | null>(null)

  useEffect(() => {
    if (config.data) {
      setForm((prev) => ({
        ...toForm(config.data),
        auto_compress_token_limit: prev.auto_compress_token_limit,
      }))
    }
  }, [config.data])

  useEffect(() => {
    setForm((prev) => ({
      ...prev,
      auto_compress_token_limit: compaction.data
        ? String(compaction.data.auto_compress_token_limit)
        : "0",
    }))
  }, [compaction.data, sessionId, roomId])

  const patch = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }))
    setFlash(null)
  }

  const handleFetchModels = () => {
    models.mutate({
      api_key: form.api_key.trim() || null,
      base_url: form.base_url.trim(),
    })
  }

  const handleTestConnection = () => {
    setFlash(null)
    testConfig.mutate({
      api_key: form.api_key.trim() || null,
      base_url: form.base_url.trim(),
      model: form.model.trim(),
      api_dialect: form.api_dialect || "auto",
    })
  }

  const handleSave = () => {
    const parsedCompactionLimit = Number.parseInt(
      form.auto_compress_token_limit,
      10,
    )
    const autoCompressTokenLimit =
      Number.isFinite(parsedCompactionLimit) && parsedCompactionLimit >= 0
        ? parsedCompactionLimit
        : 0
    const payload: ConfigSaveRequest = {
      model: form.model.trim(),
      base_url: form.base_url.trim(),
      beta_base_url: form.beta_base_url.trim(),
      api_dialect: form.api_dialect || "auto",
      thinking: form.thinking,
      reasoning_effort: form.reasoning_effort,
      temperature: Number(form.temperature),
      max_tokens: Number.parseInt(form.max_tokens, 10) || 2048,
      top_p: Number(form.top_p),
      system_prompt: form.system_prompt,
      player_model: form.player_model.trim(),
      player_base_url: form.player_base_url.trim(),
      player_api_dialect: form.player_api_dialect,
      player_thinking: form.player_thinking,
      player_reasoning_effort: form.player_reasoning_effort,
      utility_model: form.utility_model.trim(),
      utility_base_url: form.utility_base_url.trim(),
      utility_api_dialect: form.utility_api_dialect,
    }
    if (form.api_key.trim()) payload.api_key = form.api_key.trim()
    if (form.player_api_key.trim()) payload.player_api_key = form.player_api_key.trim()
    if (form.utility_api_key.trim()) payload.utility_api_key = form.utility_api_key.trim()

    save.mutate(payload, {
      onSuccess: (data) => {
        setForm((prev) => ({
          ...prev,
          api_key: "",
          player_api_key: "",
          utility_api_key: "",
        }))
        const finish = () => {
          setFlash(
            data.configured
              ? "配置已保存，正在校验 API Key 与额度…"
              : "已保存，但还缺少 Key 或模型，暂时无法对局。",
          )
          if (data.configured) {
            testConfig.mutate(
              {},
              {
                onSuccess: (res) => {
                  setFlash(res.ok ? `配置已保存并验证通过（${res.latency_ms} ms）。` : null)
                },
                onError: () => {
                  setFlash(null)
                },
              },
            )
          }
          onSaved?.()
        }
        if (!sessionId && !roomId) {
          finish()
          return
        }
        updateCompaction.mutate(autoCompressTokenLimit, {
          onSuccess: finish,
        })
      },
    })
  }
  const compactionAvailable = Boolean(sessionId || roomId)

  const keyIsSet = Boolean(config.data?.api_key_set)
  const reasoningIndex = Math.max(
    0,
    REASONING_LEVELS.indexOf(form.reasoning_effort as (typeof REASONING_LEVELS)[number]),
  )

  if (config.isPending) return <LoadingState label="读取配置" className="py-10" />
  if (config.isError) {
    return (
      <ErrorState
        error={config.error}
        onRetry={() => void config.refetch()}
        className="py-10"
      />
    )
  }

  return (
    <div className="space-y-5">
      <section className="space-y-3">
        <h2 className="flex items-center gap-2 text-h2 text-foreground">
          <ServerCog className="size-4 text-muted-foreground" />
          API 基础接口配置
        </h2>

        <div className="space-y-1.5">
          <Label htmlFor="cfg-base-url" className="text-[11px]">
            接口端点（Base URL）
          </Label>
          <Input
            id="cfg-base-url"
            value={form.base_url}
            onChange={(event) => patch("base_url", event.target.value)}
            placeholder="https://api.deepseek.com"
          />
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="cfg-api-key" className="text-[11px]">
            服务密钥（API Key）
          </Label>
          <Input
            id="cfg-api-key"
            type="password"
            autoComplete="off"
            value={form.api_key}
            placeholder={keyIsSet ? "已保存 · 留空则保持原 Key 不变" : "sk-..."}
            onChange={(event) => patch("api_key", event.target.value)}
          />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 rounded-control border border-border bg-surface-soft px-3 py-2">
          <span className="min-w-0 flex-1 truncate text-caption text-muted-foreground">
            当前模型：
            <span className="ml-1 font-mono text-foreground">
              {form.model || "（未设置）"}
            </span>
          </span>
          <div className="flex shrink-0 items-center gap-1.5">
            <Button variant="secondary" size="sm" loading={models.isPending} onClick={handleFetchModels}>
              <RefreshCw className="size-3.5" />
              刷新模型列表
            </Button>
            <Button
              variant="secondary"
              size="sm"
              loading={testConfig.isPending}
              onClick={handleTestConnection}
            >
              <PlugZap className="size-3.5" />
              测试连接
            </Button>
          </div>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="cfg-model" className="text-[11px]">
            模型名称
          </Label>
          <Input
            id="cfg-model"
            list="cfg-model-options"
            value={form.model}
            placeholder="deepseek-chat"
            onChange={(event) => patch("model", event.target.value)}
          />
          <datalist id="cfg-model-options">
            {(models.data?.models ?? []).map((name) => (
              <option key={name} value={name} />
            ))}
          </datalist>
          {models.isError ? (
            <p className="text-caption text-danger">
              {describeError(models.error).description}
            </p>
          ) : models.data?.error ? (
            <p className="text-caption text-danger">{models.data.error}</p>
          ) : models.data ? (
            <p className="text-caption text-success">
              拉取到 {models.data.models.length} 个模型，可下拉选择。
            </p>
          ) : null}
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="cfg-api-dialect" className="text-[11px]">
            供应商兼容模式
          </Label>
          <select
            id="cfg-api-dialect"
            value={form.api_dialect}
            onChange={(event) => patch("api_dialect", event.target.value)}
            className="h-9 w-full rounded-control border border-border bg-surface-soft px-3 text-body text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            {DIALECT_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            {!status.data?.configured ? (
              <Badge variant="danger">
                <XCircle className="size-3" />
                未就绪
              </Badge>
            ) : status.data.api_status === "auth_error" ? (
              <Badge variant="danger">
                <XCircle className="size-3" />
                Key 失效
              </Badge>
            ) : status.data.api_status === "quota_error" ? (
              <Badge variant="danger">
                <XCircle className="size-3" />
                额度不足
              </Badge>
            ) : status.data.api_status === "error" ? (
              <Badge variant="danger">
                <XCircle className="size-3" />
                连接异常
              </Badge>
            ) : status.data.api_status === "ok" ? (
              <Badge variant="success">
                <CheckCircle2 className="size-3" />
                可用（已验证）
              </Badge>
            ) : (
              <Badge variant="neutral">
                <CheckCircle2 className="size-3" />
                已配置（未验证）
              </Badge>
            )}
            <span className="text-caption text-muted-foreground">
              后端只回传「是否已设置 Key」，永不返回真实 API Key。
            </span>
          </div>
          {testConfig.isError ? (
            <p className="text-caption text-danger">
              {describeError(testConfig.error).description}
            </p>
          ) : testConfig.data ? (
            <p
              className={
                testConfig.data.ok
                  ? "text-caption text-success"
                  : "text-caption text-danger"
              }
            >
              {testConfig.data.ok
                ? `${testConfig.data.message}（${testConfig.data.latency_ms} ms）`
                : testConfig.data.message}
            </p>
          ) : status.data?.api_error_message ? (
            <p className="text-caption text-danger">{status.data.api_error_message}</p>
          ) : null}
        </div>
      </section>

      <Collapsible
        title="推理模型参数"
        hint={`主:${form.reasoning_effort} · 玩家:${form.player_reasoning_effort === "inherit" ? "跟随" : form.player_reasoning_effort}`}
        defaultOpen
      >
        <div className="space-y-5 pt-1">
          <div className="flex items-center justify-between gap-3">
            <div className="min-w-0">
              <p className="text-body text-foreground">深度思考推理（Reasoning）</p>
              <p className="text-caption text-muted-foreground">
                开启后 AI 会展开复杂的心理推导和故事暗线构思，更慢也更贵。
              </p>
            </div>
            <Switch
              checked={form.thinking === "enabled"}
              onCheckedChange={(next) => patch("thinking", next ? "enabled" : "disabled")}
              aria-label="深度思考推理"
            />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <Label className="text-[11px]">推理强度（Reasoning Effort）</Label>
              <span className="font-mono text-caption text-muted-foreground">
                {form.reasoning_effort}
              </span>
            </div>
            <Slider
              aria-label="推理强度"
              min={0}
              max={REASONING_LEVELS.length - 1}
              step={1}
              value={reasoningIndex}
              onValueChange={(index) =>
                patch("reasoning_effort", REASONING_LEVELS[index] ?? "high")
              }
            />
            <p className="text-caption text-muted-foreground">
              {REASONING_LABELS[form.reasoning_effort]}
            </p>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <Label htmlFor="cfg-player-reasoning-effort" className="text-[11px]">
                AI 玩家思考深度（Player Reasoning Effort）
              </Label>
              <span className="font-mono text-caption text-muted-foreground">
                {form.player_reasoning_effort}
              </span>
            </div>
            <select
              id="cfg-player-reasoning-effort"
              aria-label="AI 玩家思考深度"
              value={form.player_reasoning_effort}
              onChange={(event) => patch("player_reasoning_effort", event.target.value)}
              className="h-9 w-full rounded-control border border-border bg-surface-soft px-3 text-body text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
            >
              {PLAYER_REASONING_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
            <p className="text-caption text-muted-foreground">
              独立控制 AI 玩家的思考深度（默认低），既保留推理能力又避免多 AI 讨论长尾等待。
            </p>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <Label className="text-[11px]">随机温度（Temperature）</Label>
              <span className="font-mono text-caption text-muted-foreground">
                {Number(form.temperature).toFixed(2)}
              </span>
            </div>
            <Slider
              aria-label="随机温度"
              min={0}
              max={2}
              step={0.01}
              value={Number(form.temperature)}
              onValueChange={(value) => patch("temperature", String(value))}
            />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <Label className="text-[11px]">核采样（Top P）</Label>
              <span className="font-mono text-caption text-muted-foreground">
                {Number(form.top_p).toFixed(2)}
              </span>
            </div>
            <Slider
              aria-label="核采样"
              min={0}
              max={1}
              step={0.01}
              value={Number(form.top_p)}
              onValueChange={(value) => patch("top_p", String(value))}
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="cfg-max-tokens" className="text-[11px]">
              单次最大输出限制（Max Tokens）
            </Label>
            <Input
              id="cfg-max-tokens"
              inputMode="numeric"
              value={form.max_tokens}
              onChange={(event) => patch("max_tokens", event.target.value)}
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="cfg-auto-compress-tokens" className="text-[11px]">
              自动压缩阈值（Auto Compaction Tokens）
            </Label>
            <Input
              id="cfg-auto-compress-tokens"
              inputMode="numeric"
              value={form.auto_compress_token_limit}
              disabled={!compactionAvailable || compaction.isPending}
              onChange={(event) =>
                patch("auto_compress_token_limit", event.target.value)
              }
            />
            <p className="text-caption text-muted-foreground">
              0 表示关闭自动压缩。
              {compactionAvailable
                ? ""
                : " 进入单人对局或联机房间后可设置。"}
            </p>
            {compaction.isError ? (
              <p className="text-caption text-danger">
                {describeError(compaction.error).description}
              </p>
            ) : null}
          </div>
        </div>
      </Collapsible>

      <Collapsible
        title="分层模型路由（可选）"
        hint={
          form.player_model || form.utility_model
            ? "已自定义档位"
            : "默认继承主模型"
        }
      >
        <div className="space-y-4 pt-1">
          <p className="text-caption text-muted-foreground">
            全部留空则所有角色均使用上方主模型。按需填写可为 AI 玩家或后台压缩/调度指定更经济的模型。
          </p>

          <div className="space-y-2 rounded-control border border-border bg-surface-soft/50 p-3">
            <p className="text-caption font-medium text-foreground">AI 玩家档位</p>
            <div className="grid gap-2 sm:grid-cols-2">
              <Input
                value={form.player_model}
                placeholder="模型名（留空继承主模型）"
                onChange={(event) => patch("player_model", event.target.value)}
              />
              <select
                aria-label="AI 玩家思考模式"
                value={form.player_thinking}
                onChange={(event) => patch("player_thinking", event.target.value)}
                className="h-9 rounded-control border border-border bg-background px-2.5 text-caption text-foreground outline-none"
              >
                <option value="">思考模式：继承主配置</option>
                <option value="enabled">开启思考</option>
                <option value="disabled">关闭思考</option>
              </select>
            </div>
            <div className="grid gap-2 sm:grid-cols-2">
              <Input
                value={form.player_base_url}
                placeholder="独立 Base URL（可选）"
                onChange={(event) => patch("player_base_url", event.target.value)}
              />
              <Input
                type="password"
                autoComplete="off"
                value={form.player_api_key}
                placeholder={
                  config.data?.player_api_key_set
                    ? "独立 Key 已保存（留空不变）"
                    : "独立 API Key（可选）"
                }
                onChange={(event) => patch("player_api_key", event.target.value)}
              />
            </div>
          </div>

          <div className="space-y-2 rounded-control border border-border bg-surface-soft/50 p-3">
            <p className="text-caption font-medium text-foreground">
              辅助工具档位（压缩 / 摘要 / 发言调度，自动关闭思考）
            </p>
            <div className="grid gap-2 sm:grid-cols-2">
              <Input
                value={form.utility_model}
                placeholder="模型名（留空继承主模型）"
                onChange={(event) => patch("utility_model", event.target.value)}
              />
              <select
                aria-label="辅助模型兼容模式"
                value={form.utility_api_dialect}
                onChange={(event) => patch("utility_api_dialect", event.target.value)}
                className="h-9 rounded-control border border-border bg-background px-2.5 text-caption text-foreground outline-none"
              >
                <option value="">兼容模式：继承主配置</option>
                {DIALECT_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div className="grid gap-2 sm:grid-cols-2">
              <Input
                value={form.utility_base_url}
                placeholder="独立 Base URL（可选）"
                onChange={(event) => patch("utility_base_url", event.target.value)}
              />
              <Input
                type="password"
                autoComplete="off"
                value={form.utility_api_key}
                placeholder={
                  config.data?.utility_api_key_set
                    ? "独立 Key 已保存（留空不变）"
                    : "独立 API Key（可选）"
                }
                onChange={(event) => patch("utility_api_key", event.target.value)}
              />
            </div>
          </div>
        </div>
      </Collapsible>

      <Collapsible
        title="核心主持人系统 Prompt"
        hint={`${form.system_prompt.length} 字`}
      >
        <div className="space-y-2 pt-1">
          <Textarea
            rows={6}
            value={form.system_prompt}
            onChange={(event) => patch("system_prompt", event.target.value)}
            placeholder="留空表示使用默认提示词。"
            className="font-mono text-mono"
          />
        </div>
      </Collapsible>

      <Collapsible title="界面主题">
        <div className="pt-1">
          <Segmented<Theme>
            value={theme}
            onChange={setTheme}
            options={[
              { value: "dark", label: "深色沉浸" },
              { value: "light", label: "浅色樱花" },
            ]}
          />
        </div>
      </Collapsible>

      <section className="rounded-card border border-border bg-surface-soft p-3.5">
        <p className="text-caption text-muted-foreground">服务状态</p>
        {health.isPending ? (
          <LoadingState label="检查服务状态" className="py-3" />
        ) : health.isError ? (
          <p className="mt-1 text-body text-danger">未连接</p>
        ) : (
          <p className="mt-1 flex items-center gap-2 text-body text-foreground">
            <span className="size-1.5 rounded-full bg-success" />
            {health.data?.status} · {health.data?.sessions ?? 0} 个会话
          </p>
        )}
        <Link
          to="/stats"
          className="mt-2 inline-block text-caption text-accent underline"
        >
          查看服务与统计
        </Link>
      </section>

      {flash ? <InlineNotice tone="success">{flash}</InlineNotice> : null}
      {save.isError ? (
        <InlineNotice tone="danger" title={describeError(save.error).title}>
          {describeError(save.error).description}
        </InlineNotice>
      ) : null}
      {updateCompaction.isError ? (
        <InlineNotice
          tone="danger"
          title={describeError(updateCompaction.error).title}
        >
          {describeError(updateCompaction.error).description}
        </InlineNotice>
      ) : null}

      <Button
        variant="primary"
        size="md"
        className="w-full"
        loading={save.isPending || updateCompaction.isPending}
        onClick={handleSave}
      >
        <Save className="size-4" />
        保存配置
      </Button>

      <p className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
        <KeyRound className="size-3" />
        保存后写入项目根目录的 config.ini，进行中的对局会原地就绪。
      </p>
    </div>
  )
}
