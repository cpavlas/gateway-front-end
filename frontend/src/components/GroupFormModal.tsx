import React, { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Gamepad2, Search, Trash2, Users, X } from 'lucide-react'
import {
  apiClient,
  type ControllableAppMeta,
  type DeviceItem,
  type GroupAppPolicyInput,
  type GroupColor,
  type GroupItem,
} from '../api/client'

const FALLBACK_NON_GLOBAL_APPS: ControllableAppMeta[] = [
  {
    app_key: 'roblox',
    display_name: 'Roblox',
    show_global_quick_toggle: false,
  },
]

interface GroupFormModalProps {
  isOpen: boolean
  editingGroup: GroupItem | null
  allDevices: DeviceItem[]
  onClose: () => void
  onDeleted?: (deletedGroupId: number) => void
}

const COLOR_OPTIONS: { key: GroupColor; label: string; dotClass: string; badgeClass: string }[] = [
  {
    key: 'indigo',
    label: 'Indigo',
    dotClass: 'bg-indigo-400',
    badgeClass: 'border-indigo-500/40 bg-indigo-500/15 text-indigo-200',
  },
  {
    key: 'emerald',
    label: 'Emerald',
    dotClass: 'bg-emerald-400',
    badgeClass: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200',
  },
  {
    key: 'amber',
    label: 'Amber',
    dotClass: 'bg-amber-400',
    badgeClass: 'border-amber-500/40 bg-amber-500/15 text-amber-200',
  },
  {
    key: 'rose',
    label: 'Rose',
    dotClass: 'bg-rose-400',
    badgeClass: 'border-rose-500/40 bg-rose-500/15 text-rose-200',
  },
  {
    key: 'cyan',
    label: 'Cyan',
    dotClass: 'bg-cyan-400',
    badgeClass: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200',
  },
  {
    key: 'violet',
    label: 'Violet',
    dotClass: 'bg-violet-400',
    badgeClass: 'border-violet-500/40 bg-violet-500/15 text-violet-200',
  },
  {
    key: 'slate',
    label: 'Slate',
    dotClass: 'bg-slate-400',
    badgeClass: 'border-slate-500/40 bg-slate-500/15 text-slate-200',
  },
]

export function getGroupBadgeClasses(color: string): string {
  const found = COLOR_OPTIONS.find((c) => c.key === color)
  return found ? found.badgeClass : COLOR_OPTIONS[0].badgeClass
}

export const GroupFormModal: React.FC<GroupFormModalProps> = ({
  isOpen,
  editingGroup,
  allDevices,
  onClose,
  onDeleted,
}) => {
  const queryClient = useQueryClient()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [colorBadge, setColorBadge] = useState<GroupColor>('indigo')
  const [selectedDeviceIds, setSelectedDeviceIds] = useState<number[]>([])
  const [dailyYoutubeLimitMinutes, setDailyYoutubeLimitMinutes] = useState<number | null>(null)
  const [appPoliciesDraft, setAppPoliciesDraft] = useState<Record<string, GroupAppPolicyInput>>({})
  const [memberSearch, setMemberSearch] = useState('')
  const [errorMessage, setErrorMessage] = useState<string | null>(null)

  const { data: controllableAppsData } = useQuery({
    queryKey: ['controllableApps'],
    queryFn: () => apiClient.getControllableApps(),
    staleTime: 5 * 60_000,
    retry: false,
  })

  const nonGlobalApps = useMemo(() => {
    const apiApps = (controllableAppsData?.apps ?? []).filter(
      (app) => !app.show_global_quick_toggle,
    )
    return apiApps.length > 0 ? apiApps : FALLBACK_NON_GLOBAL_APPS
  }, [controllableAppsData])

  useEffect(() => {
    if (!isOpen) return
    const nextDraft: Record<string, GroupAppPolicyInput> = {}
    if (editingGroup) {
      setName(editingGroup.name)
      setDescription(editingGroup.description ?? '')
      setColorBadge((editingGroup.color_badge as GroupColor) || 'indigo')
      setSelectedDeviceIds(editingGroup.member_device_ids ?? [])
      setDailyYoutubeLimitMinutes(editingGroup.daily_youtube_limit_minutes ?? null)
      for (const pol of editingGroup.app_policies ?? []) {
        if (pol.app_key === 'youtube') continue
        nextDraft[pol.app_key] = {
          app_key: pol.app_key,
          is_enabled: Boolean(pol.is_enabled),
          daily_limit_minutes: pol.daily_limit_minutes ?? null,
          is_manually_blocked: Boolean(pol.is_manually_blocked),
        }
      }
    } else {
      setName('')
      setDescription('')
      setColorBadge('indigo')
      setSelectedDeviceIds([])
      setDailyYoutubeLimitMinutes(null)
    }
    setAppPoliciesDraft(nextDraft)
    setMemberSearch('')
    setErrorMessage(null)
  }, [isOpen, editingGroup])

  const filteredDevices = useMemo(() => {
    const q = memberSearch.trim().toLowerCase()
    if (!q) return allDevices
    return allDevices.filter(
      (d) =>
        d.effective_name.toLowerCase().includes(q) ||
        (d.ipv4_address && d.ipv4_address.toLowerCase().includes(q)) ||
        d.mac_address.toLowerCase().includes(q) ||
        (d.vendor && d.vendor.toLowerCase().includes(q)),
    )
  }, [allDevices, memberSearch])

  const currentlyAssignedDevices = useMemo(() => {
    const deviceMap = new Map<number, DeviceItem>()
    for (const member of editingGroup?.members ?? []) {
      deviceMap.set(member.id, member)
    }
    for (const dev of allDevices) {
      deviceMap.set(dev.id, dev)
    }
    return selectedDeviceIds
      .map((id) => deviceMap.get(id))
      .filter((dev): dev is DeviceItem => dev !== undefined)
      .sort((a, b) => a.effective_name.localeCompare(b.effective_name))
  }, [allDevices, editingGroup, selectedDeviceIds])

  const saveMutation = useMutation({
    mutationFn: async () => {
      const cleanedName = name.trim()
      if (!cleanedName) {
        throw new Error('Group name is required.')
      }
      const appPoliciesPayload: GroupAppPolicyInput[] = nonGlobalApps
        .filter((app) => app.app_key in appPoliciesDraft)
        .map((app) => {
          const item = appPoliciesDraft[app.app_key]
          return {
            app_key: app.app_key,
            is_enabled: Boolean(item.is_enabled),
            daily_limit_minutes: item.is_enabled ? (item.daily_limit_minutes ?? null) : null,
            is_manually_blocked: item.is_enabled ? Boolean(item.is_manually_blocked) : false,
          }
        })
      if (editingGroup) {
        return await apiClient.updateGroup(editingGroup.id, {
          name: cleanedName,
          description: description.trim(),
          color_badge: colorBadge,
          device_ids: selectedDeviceIds,
          daily_youtube_limit_minutes: dailyYoutubeLimitMinutes,
          app_policies: appPoliciesPayload,
        })
      }
      return await apiClient.createGroup({
        name: cleanedName,
        description: description.trim(),
        color_badge: colorBadge,
        device_ids: selectedDeviceIds,
        daily_youtube_limit_minutes: dailyYoutubeLimitMinutes,
        app_policies: appPoliciesPayload,
      })
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['groups'] })
      void queryClient.invalidateQueries({ queryKey: ['devices'] })
      onClose()
    },
    onError: (err: unknown) => {
      setErrorMessage(err instanceof Error ? err.message : 'Failed to save group.')
    },
  })

  const deleteMutation = useMutation({
    mutationFn: async () => {
      if (!editingGroup) return
      await apiClient.deleteGroup(editingGroup.id)
      return editingGroup.id
    },
    onSuccess: (deletedId) => {
      void queryClient.invalidateQueries({ queryKey: ['groups'] })
      void queryClient.invalidateQueries({ queryKey: ['devices'] })
      if (deletedId !== undefined && onDeleted) {
        onDeleted(deletedId)
      }
      onClose()
    },
    onError: (err: unknown) => {
      setErrorMessage(err instanceof Error ? err.message : 'Failed to delete group.')
    },
  })

  if (!isOpen) return null

  const toggleDeviceSelection = (deviceId: number) => {
    setSelectedDeviceIds((prev) =>
      prev.includes(deviceId) ? prev.filter((id) => id !== deviceId) : [...prev, deviceId],
    )
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-label={editingGroup ? `Edit Group ${editingGroup.name}` : 'Create Device Group'}
      data-testid="group-form-modal"
    >
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-900 shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-800 bg-slate-950/80 px-6 py-4">
          <div className="flex items-center gap-2.5">
            <Users className="h-5 w-5 text-indigo-400" aria-hidden="true" />
            <h2 className="text-base font-bold text-slate-100">
              {editingGroup ? `Edit Profile: ${editingGroup.name}` : 'Create Device Group / Profile'}
            </h2>
          </div>
          <button
            type="button"
            aria-label="Close group modal"
            onClick={onClose}
            className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100 cursor-pointer"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        {/* Body */}
        <form
          onSubmit={(e) => {
            e.preventDefault()
            saveMutation.mutate()
          }}
          className="flex-1 space-y-5 overflow-y-auto p-6"
        >
          {errorMessage && (
            <div
              role="alert"
              className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200"
            >
              {errorMessage}
            </div>
          )}

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label
                htmlFor="group-name-input"
                className="block text-xs font-semibold uppercase tracking-wider text-slate-300"
              >
                Group / Profile Name *
              </label>
              <input
                id="group-name-input"
                type="text"
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g., Kids Devices, Living Room Media"
                className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div>
              <label
                htmlFor="group-desc-input"
                className="block text-xs font-semibold uppercase tracking-wider text-slate-300"
              >
                Description (Optional)
              </label>
              <input
                id="group-desc-input"
                type="text"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="Phones, tablets, and consoles..."
                className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          {/* Color Badge Selector */}
          <div>
            <span className="block text-xs font-semibold uppercase tracking-wider text-slate-300">
              Badge Color
            </span>
            <div className="mt-2 flex flex-wrap gap-2">
              {COLOR_OPTIONS.map((c) => (
                <button
                  key={c.key}
                  type="button"
                  data-testid={`group-color-${c.key}`}
                  onClick={() => setColorBadge(c.key)}
                  className={`inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs font-semibold transition cursor-pointer ${
                    colorBadge === c.key
                      ? `${c.badgeClass} ring-2 ring-indigo-400/60`
                      : 'border-slate-800 bg-slate-950 text-slate-400 hover:bg-slate-800'
                  }`}
                >
                  <span className={`h-2.5 w-2.5 rounded-full ${c.dotClass}`} />
                  <span>{c.label}</span>
                </button>
              ))}
            </div>
          </div>

          {/* Daily YouTube Viewing Quota (FB-P17-006) */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <label
                  htmlFor="group-daily-youtube-limit-select"
                  className="block text-xs font-semibold uppercase tracking-wider text-slate-300"
                >
                  Daily YouTube Viewing Time Quota
                </label>
                <p className="mt-0.5 text-[11px] text-slate-400">
                  Automatically blocks YouTube for non-protected group members once today&apos;s
                  combined watch time hits this cap (resets at midnight; Bonus Timers override).
                </p>
              </div>
            </div>
            <div className="mt-2.5 flex flex-wrap items-center gap-2.5">
              <select
                id="group-daily-youtube-limit-select"
                data-testid="group-daily-youtube-limit-select"
                aria-label="Daily YouTube limit preset"
                value={
                  dailyYoutubeLimitMinutes === null
                    ? 'none'
                    : [30, 60, 90, 120, 180].includes(dailyYoutubeLimitMinutes)
                      ? String(dailyYoutubeLimitMinutes)
                      : 'custom'
                }
                onChange={(e) => {
                  const val = e.target.value
                  if (val === 'none') {
                    setDailyYoutubeLimitMinutes(null)
                  } else if (val === 'custom') {
                    setDailyYoutubeLimitMinutes((prev) => prev ?? 45)
                  } else {
                    setDailyYoutubeLimitMinutes(Number(val))
                  }
                }}
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="none">None (Unlimited)</option>
                <option value="30">30m / day</option>
                <option value="60">1h / day (60m)</option>
                <option value="90">1.5h / day (90m)</option>
                <option value="120">2h / day (120m)</option>
                <option value="180">3h / day (180m)</option>
                <option value="custom">Custom minutes...</option>
              </select>

              <div className="flex items-center gap-1.5">
                <input
                  id="group-daily-youtube-limit-input"
                  type="number"
                  min={1}
                  max={1440}
                  step={1}
                  data-testid="group-daily-youtube-limit-input"
                  aria-label="Daily YouTube limit in minutes"
                  placeholder="Unlimited"
                  value={dailyYoutubeLimitMinutes ?? ''}
                  onChange={(e) => {
                    const raw = e.target.value.trim()
                    if (!raw) {
                      setDailyYoutubeLimitMinutes(null)
                      return
                    }
                    const parsed = Number.parseInt(raw, 10)
                    if (!Number.isNaN(parsed)) {
                      setDailyYoutubeLimitMinutes(Math.max(1, Math.min(1440, parsed)))
                    }
                  }}
                  className="w-28 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-slate-100 placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
                />
                <span className="text-xs text-slate-400">min / day</span>
              </div>
            </div>
          </div>

          {/* Extensible Application Tracking & Daily Limits (FB-P20-001) */}
          <div
            data-testid="group-app-policies-section"
            className="rounded-xl border border-slate-800 bg-slate-950/60 p-3.5 space-y-3"
          >
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                Application Tracking &amp; Daily Limits
              </h3>
              <p className="mt-0.5 text-[11px] text-slate-400">
                Opt-in per-profile tracking and time quotas for specific apps (e.g., Roblox).
                Apps enabled here appear as an inline Enable / Disable pill on this group card.
              </p>
            </div>
            <div className="space-y-2.5">
              {nonGlobalApps.map((app) => {
                const current = appPoliciesDraft[app.app_key] ?? {
                  app_key: app.app_key,
                  is_enabled: false,
                  daily_limit_minutes: null,
                  is_manually_blocked: false,
                }
                const limitVal = current.daily_limit_minutes ?? null
                return (
                  <div
                    key={app.app_key}
                    data-testid={`group-app-policy-row-${app.app_key}`}
                    className="rounded-lg border border-slate-800/90 bg-slate-900/70 p-3 space-y-2.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <label className="inline-flex items-center gap-2 cursor-pointer text-xs font-semibold text-slate-100">
                        <input
                          type="checkbox"
                          data-testid={`group-app-enabled-${app.app_key}`}
                          checked={Boolean(current.is_enabled)}
                          onChange={(e) => {
                            const checked = e.target.checked
                            setAppPoliciesDraft((prev) => ({
                              ...prev,
                              [app.app_key]: {
                                ...current,
                                app_key: app.app_key,
                                is_enabled: checked,
                              },
                            }))
                          }}
                          className="h-4 w-4 rounded border-slate-600 bg-slate-950 text-sky-500 focus:ring-sky-500"
                        />
                        <Gamepad2 className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                        <span>Enable {app.display_name} Tracking &amp; Limits</span>
                      </label>

                      {current.is_enabled && (
                        <button
                          type="button"
                          data-testid={`group-app-manual-block-${app.app_key}`}
                          aria-pressed={Boolean(current.is_manually_blocked)}
                          onClick={() =>
                            setAppPoliciesDraft((prev) => ({
                              ...prev,
                              [app.app_key]: {
                                ...current,
                                app_key: app.app_key,
                                is_manually_blocked: !current.is_manually_blocked,
                              },
                            }))
                          }
                          className={`rounded-md border px-2.5 py-1 text-[11px] font-semibold transition cursor-pointer ${
                            current.is_manually_blocked
                              ? 'border-rose-500/40 bg-rose-500/15 text-rose-200'
                              : 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                          }`}
                        >
                          {current.is_manually_blocked
                            ? `${app.display_name}: Disabled`
                            : `${app.display_name}: Allowed`}
                        </button>
                      )}
                    </div>

                    {current.is_enabled && (
                      <div className="flex flex-wrap items-center gap-2.5 pt-1">
                        <select
                          data-testid={`group-app-limit-select-${app.app_key}`}
                          aria-label={`Daily ${app.display_name} limit preset`}
                          value={
                            limitVal === null
                              ? 'none'
                              : [30, 60, 90, 120, 180].includes(limitVal)
                                ? String(limitVal)
                                : 'custom'
                          }
                          onChange={(e) => {
                            const val = e.target.value
                            const nextLimit =
                              val === 'none'
                                ? null
                                : val === 'custom'
                                  ? (limitVal ?? 45)
                                  : Number(val)
                            setAppPoliciesDraft((prev) => ({
                              ...prev,
                              [app.app_key]: {
                                ...current,
                                app_key: app.app_key,
                                daily_limit_minutes: nextLimit,
                              },
                            }))
                          }}
                          className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
                        >
                          <option value="none">None (Unlimited)</option>
                          <option value="30">30m / day</option>
                          <option value="60">1h / day (60m)</option>
                          <option value="90">1.5h / day (90m)</option>
                          <option value="120">2h / day (120m)</option>
                          <option value="180">3h / day (180m)</option>
                          <option value="custom">Custom minutes...</option>
                        </select>

                        <div className="flex items-center gap-1.5">
                          <input
                            type="number"
                            min={1}
                            max={1440}
                            step={1}
                            data-testid={`group-app-limit-input-${app.app_key}`}
                            aria-label={`Daily ${app.display_name} limit in minutes`}
                            placeholder="Unlimited"
                            value={limitVal ?? ''}
                            onChange={(e) => {
                              const raw = e.target.value.trim()
                              const parsed = raw ? Number.parseInt(raw, 10) : null
                              const nextLimit =
                                parsed === null || Number.isNaN(parsed)
                                  ? null
                                  : Math.max(1, Math.min(1440, parsed))
                              setAppPoliciesDraft((prev) => ({
                                ...prev,
                                [app.app_key]: {
                                  ...current,
                                  app_key: app.app_key,
                                  daily_limit_minutes: nextLimit,
                                },
                              }))
                            }}
                            className="w-28 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-slate-100 placeholder-slate-500 focus:border-sky-500 focus:outline-none"
                          />
                          <span className="text-xs text-slate-400">min / day</span>
                        </div>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </div>

          {/* Current Group Members Summary Card (FB-P19-008) */}
          <div
            data-testid="group-current-members-card"
            className="rounded-xl border border-slate-800 bg-slate-950/70 p-3 space-y-2"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-semibold uppercase tracking-wider text-indigo-300">
                Current Group Members ({currentlyAssignedDevices.length})
              </span>
              {selectedDeviceIds.length > 0 && (
                <button
                  type="button"
                  onClick={() => setSelectedDeviceIds([])}
                  className="text-[11px] text-slate-400 hover:text-slate-200 underline cursor-pointer"
                >
                  Remove All
                </button>
              )}
            </div>
            {currentlyAssignedDevices.length === 0 ? (
              <p className="text-xs text-slate-500">
                No devices currently assigned to this group. Select devices below.
              </p>
            ) : (
              <div className="flex max-h-32 flex-wrap gap-1.5 overflow-y-auto pr-1">
                {currentlyAssignedDevices.map((dev) => (
                  <span
                    key={dev.id}
                    data-testid={`group-current-member-chip-${dev.id}`}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/35 bg-indigo-500/10 px-2.5 py-1 text-xs text-slate-100"
                  >
                    <span className="font-medium truncate max-w-[160px]">
                      {dev.effective_name}
                    </span>
                    {dev.ipv4_address && (
                      <span className="font-mono text-[10px] text-slate-400">
                        {dev.ipv4_address}
                      </span>
                    )}
                    <button
                      type="button"
                      data-testid={`group-remove-member-${dev.id}`}
                      aria-label={`Remove ${dev.effective_name} from group`}
                      onClick={() =>
                        setSelectedDeviceIds((prev) =>
                          prev.filter((id) => id !== dev.id),
                        )
                      }
                      className="rounded p-0.5 text-slate-400 hover:bg-rose-500/20 hover:text-rose-300 cursor-pointer"
                    >
                      <X className="h-3 w-3" aria-hidden="true" />
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>

          {/* Member Devices Assignment */}
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                Assigned Member Devices ({selectedDeviceIds.length} selected)
              </span>
              <div className="flex items-center gap-2 text-xs">
                <button
                  type="button"
                  onClick={() =>
                    setSelectedDeviceIds(
                      Array.from(
                        new Set([...selectedDeviceIds, ...filteredDevices.map((d) => d.id)]),
                      ),
                    )
                  }
                  className="text-indigo-400 hover:text-indigo-300 underline cursor-pointer"
                >
                  Select All Shown
                </button>
                <span className="text-slate-600">|</span>
                <button
                  type="button"
                  onClick={() => setSelectedDeviceIds([])}
                  className="text-slate-400 hover:text-slate-200 underline cursor-pointer"
                >
                  Clear All
                </button>
              </div>
            </div>

            <div className="relative mt-2">
              <Search
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-500"
                aria-hidden="true"
              />
              <input
                type="search"
                aria-label="Filter member devices"
                value={memberSearch}
                onChange={(e) => setMemberSearch(e.target.value)}
                placeholder="Filter devices by name, IP, MAC, or vendor..."
                className="w-full rounded-lg border border-slate-700 bg-slate-950 pl-8 pr-3 py-1.5 text-xs text-slate-100 placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div className="mt-2 max-h-56 divide-y divide-slate-800/80 overflow-y-auto rounded-xl border border-slate-800 bg-slate-950/60">
              {filteredDevices.length === 0 ? (
                <p className="p-4 text-center text-xs text-slate-500">
                  No devices match your filter.
                </p>
              ) : (
                filteredDevices.map((dev) => {
                  const isSelected = selectedDeviceIds.includes(dev.id)
                  return (
                    <label
                      key={dev.id}
                      data-testid={`group-member-option-${dev.id}`}
                      className={`flex items-center justify-between gap-3 px-3.5 py-2.5 text-xs transition cursor-pointer ${
                        isSelected ? 'bg-indigo-500/10' : 'hover:bg-slate-900/70'
                      }`}
                    >
                      <div className="flex items-center gap-3 min-w-0">
                        <input
                          type="checkbox"
                          checked={isSelected}
                          onChange={() => toggleDeviceSelection(dev.id)}
                          className="h-4 w-4 rounded border-slate-600 bg-slate-900 text-indigo-600 focus:ring-indigo-500"
                        />
                        <span
                          className={`h-2 w-2 shrink-0 rounded-full ${
                            dev.is_online ? 'bg-emerald-400' : 'bg-slate-600'
                          }`}
                        />
                        <div className="truncate">
                          <span className="font-semibold text-slate-100">
                            {dev.effective_name}
                          </span>
                          {dev.vendor && (
                            <span className="ml-2 text-slate-400">({dev.vendor})</span>
                          )}
                        </div>
                      </div>
                      <div className="flex items-center gap-2 font-mono text-[11px] text-slate-400 shrink-0">
                        <span>{dev.ipv4_address ?? 'No IP'}</span>
                        {dev.is_protected && (
                          <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">
                            Protected
                          </span>
                        )}
                      </div>
                    </label>
                  )
                })
              )}
            </div>
          </div>

          {/* Footer Buttons */}
          <div className="flex items-center justify-between border-t border-slate-800 pt-4">
            {editingGroup ? (
              <button
                type="button"
                data-testid="delete-group-btn"
                disabled={deleteMutation.isPending}
                onClick={() => deleteMutation.mutate()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 px-3 py-2 text-xs font-semibold text-rose-200 hover:bg-rose-500/25 disabled:opacity-60 cursor-pointer"
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{deleteMutation.isPending ? 'Deleting...' : 'Delete Group'}</span>
              </button>
            ) : (
              <div />
            )}

            <div className="flex items-center gap-2.5">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-slate-700 bg-slate-900 px-4 py-2 text-xs font-semibold text-slate-300 hover:bg-slate-800 cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="submit"
                data-testid="save-group-btn"
                disabled={saveMutation.isPending}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 cursor-pointer"
              >
                <Check className="h-3.5 w-3.5" aria-hidden="true" />
                <span>
                  {saveMutation.isPending
                    ? 'Saving...'
                    : editingGroup
                      ? 'Save Changes'
                      : 'Create Group'}
                </span>
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  )
}

