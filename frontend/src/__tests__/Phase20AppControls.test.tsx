import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  ALL_TELEMETRY_APPS,
  apiClient,
  type DeviceItem,
  type GroupItem,
  type NetworkOverviewResponse,
  type ScheduleRule,
} from '../api/client'
import { GroupFormModal } from '../components/GroupFormModal'
import { ScheduleFormModal } from '../components/ScheduleFormModal'
import { TimerPopoverMenu } from '../components/TimerPopoverMenu'
import { WeeklyScheduleTimeline } from '../components/WeeklyScheduleTimeline'
import { AuthProvider } from '../context/AuthContext'
import { AnalyticsPage } from '../pages/AnalyticsPage'
import { DevicesPage } from '../pages/DevicesPage'
import { SchedulesPage } from '../pages/SchedulesPage'

function createClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        refetchOnWindowFocus: false,
      },
    },
  })
}

function makeDevice(overrides: Partial<DeviceItem> = {}): DeviceItem {
  return {
    id: 1,
    mac_address: 'aa:bb:cc:dd:ee:01',
    ipv4_address: '192.168.1.50',
    hostname: 'kids-tablet',
    display_name: 'Kids Tablet',
    effective_name: 'Kids Tablet',
    vendor: 'Apple',
    interface_name: 'lan',
    lease_type: 'static',
    is_online: true,
    is_blocked: false,
    is_manually_blocked: false,
    is_youtube_blocked: false,
    is_protected: false,
    protection_reason: null,
    notes: '',
    groups: [],
    first_seen_at: '2026-12-01T00:00:00Z',
    last_seen_at: '2026-12-19T12:00:00Z',
    updated_at: '2026-12-19T12:00:00Z',
    ...overrides,
  }
}

function makeGroup(overrides: Partial<GroupItem> = {}): GroupItem {
  const member = makeDevice()
  return {
    id: 10,
    name: 'Kids Profiles',
    description: 'Tablets',
    color_badge: 'indigo',
    icon: 'users',
    access_status: 'allowed',
    youtube_status: 'allowed',
    youtube_blocked_devices: 0,
    daily_youtube_limit_minutes: null,
    today_youtube_minutes: 0,
    is_youtube_quota_reached: false,
    app_policies: [],
    total_devices: 1,
    online_devices: 1,
    blocked_devices: 0,
    protected_devices: 0,
    blockable_devices: 1,
    member_device_ids: [1],
    members: [member],
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-19T12:00:00Z',
    ...overrides,
  }
}

function mockAuthMe() {
  vi.spyOn(apiClient, 'getCurrentUser').mockResolvedValue({
    username: 'admin',
    authenticated: true,
    expires_at: '2026-12-20T00:00:00Z',
    role: 'admin',
    theme_preference: 'default',
  })
  vi.spyOn(apiClient, 'getSystemHealth').mockResolvedValue({
    overall_status: 'healthy',
    version: '1.3.3',
    services: {
      sqlite: {
        service: 'sqlite',
        status: 'healthy',
        latency_ms: 1,
        message: 'ok',
        details: {},
      },
      opnsense: {
        service: 'opnsense',
        status: 'healthy',
        latency_ms: 12,
        message: 'ok',
        details: {},
      },
      elasticsearch: {
        service: 'elasticsearch',
        status: 'healthy',
        latency_ms: 20,
        message: 'ok',
        details: {},
      },
    },
  })
}

describe('Phase 20 Extensible Group App Controls & Roblox Tracker', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    window.localStorage.clear()
    mockAuthMe()
    vi.spyOn(apiClient, 'getControllableApps').mockResolvedValue({
      apps: [
        {
          app_key: 'youtube',
          display_name: 'YouTube',
          show_global_quick_toggle: true,
        },
        {
          app_key: 'roblox',
          display_name: 'Roblox',
          show_global_quick_toggle: false,
          devices_alias: 'gateway_roblox_blocked_devices',
          domains_alias: 'gateway_roblox_domains',
          asns_alias: 'gateway_roblox_asns',
          default_asns: ['22697'],
        },
      ],
    })
  })

  it('includes roblox in telemetry metadata and renders GroupFormModal extensible policies', async () => {
    expect(ALL_TELEMETRY_APPS.some((a) => a.key === 'roblox' && a.label === 'Roblox')).toBe(true)
    const user = userEvent.setup()
    const createSpy = vi.spyOn(apiClient, 'createGroup').mockResolvedValue(makeGroup())
    const onClose = vi.fn()

    render(
      <QueryClientProvider client={createClient()}>
        <GroupFormModal
          isOpen
          editingGroup={null}
          allDevices={[makeDevice()]}
          onClose={onClose}
        />
      </QueryClientProvider>,
    )

    await user.type(screen.getByLabelText(/Group \/ Profile Name/i), 'Gamers')
    const enableCheckbox = await screen.findByTestId('group-app-enabled-roblox')
    await user.click(enableCheckbox)

    const limitSelect = await screen.findByTestId('group-app-limit-select-roblox')
    await user.selectOptions(limitSelect, '60')
    expect(screen.getByTestId('group-app-limit-input-roblox')).toHaveValue(60)

    await user.click(screen.getByTestId('group-app-manual-block-roblox'))
    expect(screen.getByTestId('group-app-manual-block-roblox')).toHaveTextContent(
      'Roblox: Disabled',
    )

    await user.click(screen.getByRole('button', { name: /Create Group/i }))
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1))
    expect(createSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'Gamers',
        app_policies: [
          {
            app_key: 'roblox',
            is_enabled: true,
            daily_limit_minutes: 60,
            is_manually_blocked: true,
          },
        ],
      }),
    )
  })

  it('renders opt-in Roblox pill on DevicesPage without any global Roblox buttons and toggles inline', async () => {
    const user = userEvent.setup()
    const unconfiguredGroup = makeGroup({ id: 10, name: 'General', app_policies: [] })
    const robloxGroup = makeGroup({
      id: 11,
      name: 'Kids',
      app_policies: [
        {
          app_key: 'roblox',
          display_name: 'Roblox',
          is_enabled: true,
          daily_limit_minutes: 60,
          today_minutes: 35,
          is_quota_reached: false,
          is_manually_blocked: false,
          is_schedule_blocked: false,
          effective_status: 'allowed',
          block_reason: null,
        },
      ],
    })
    vi.spyOn(apiClient, 'getDevices').mockResolvedValue({
      devices: [makeDevice()],
      summary: {
        total_devices: 1,
        online_devices: 1,
        blocked_devices: 0,
        protected_devices: 0,
        archived_devices: 0,
      },
      last_synced_at: '2026-12-19T12:00:00Z',
    })
    vi.spyOn(apiClient, 'getGroups').mockResolvedValue({
      groups: [unconfiguredGroup, robloxGroup],
    })
    const blockAppSpy = vi.spyOn(apiClient, 'blockGroupApp').mockResolvedValue({
      group: robloxGroup,
      action: 'app_block',
      affected_device_ids: [1],
      affected_ips: ['192.168.1.50'],
      skipped_protected_names: [],
      skipped_no_ip_names: [],
      states_killed_ips: ['192.168.1.50'],
      warnings: [],
    })

    render(
      <QueryClientProvider client={createClient()}>
        <AuthProvider>
          <DevicesPage activeTab="devices" onSelectTab={vi.fn()} />
        </AuthProvider>
      </QueryClientProvider>,
    )

    // Opt-in group shows pill; unconfigured group & device rows have NO global Roblox button
    const pill = await screen.findByTestId('group-app-pill-11-roblox')
    expect(pill).toHaveTextContent('Roblox: 35m / 60m')
    expect(screen.queryByTestId('group-app-pill-10-roblox')).not.toBeInTheDocument()
    expect(screen.queryByTestId('device-roblox-toggle-1')).not.toBeInTheDocument()

    await user.click(screen.getByTestId('group-app-toggle-11-roblox'))
    await waitFor(() => expect(blockAppSpy).toHaveBeenCalledWith(11, 'roblox'))
  })

  it('supports dynamic Roblox Only schedules in ScheduleFormModal, SchedulesPage, and timeline', async () => {
    const user = userEvent.setup()
    const robloxRule: ScheduleRule = {
      id: 42,
      name: 'No Roblox Weeknights',
      description: '',
      target_type: 'group',
      device_id: null,
      group_id: 10,
      target_name: 'Kids Profiles',
      block_mode: 'roblox',
      days_of_week: [0, 1, 2, 3, 4],
      start_time: '20:00',
      end_time: '22:00',
      timezone: 'America/Los_Angeles',
      is_enabled: true,
      is_active_now: false,
      is_snoozed: false,
      snoozed_until: null,
      created_at: '2026-12-19T00:00:00Z',
      updated_at: '2026-12-19T00:00:00Z',
    }
    const createSchedSpy = vi.spyOn(apiClient, 'createSchedule').mockResolvedValue(robloxRule)
    vi.spyOn(apiClient, 'getSchedules').mockResolvedValue({ schedules: [robloxRule] })
    vi.spyOn(apiClient, 'getGroups').mockResolvedValue({ groups: [makeGroup()] })
    vi.spyOn(apiClient, 'getDevices').mockResolvedValue({
      devices: [makeDevice()],
      summary: {
        total_devices: 1,
        online_devices: 1,
        blocked_devices: 0,
        protected_devices: 0,
        archived_devices: 0,
      },
      last_synced_at: '2026-12-19T12:00:00Z',
    })

    const { unmount } = render(
      <QueryClientProvider client={createClient()}>
        <ScheduleFormModal
          isOpen
          editingSchedule={null}
          groups={[makeGroup()]}
          devices={[makeDevice()]}
          onClose={vi.fn()}
        />
      </QueryClientProvider>,
    )

    await user.type(screen.getByTestId('schedule-name-input'), 'No Roblox Weeknights')
    await user.click(await screen.findByTestId('schedule-mode-roblox'))
    await user.click(screen.getByRole('button', { name: /Create Schedule/i }))
    await waitFor(() =>
      expect(createSchedSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'No Roblox Weeknights',
          block_mode: 'roblox',
        }),
      ),
    )
    unmount()

    render(
      <QueryClientProvider client={createClient()}>
        <AuthProvider>
          <SchedulesPage activeTab="schedules" onSelectTab={vi.fn()} />
          <WeeklyScheduleTimeline schedules={[robloxRule]} />
        </AuthProvider>
      </QueryClientProvider>,
    )

    expect(await screen.findByTestId('schedule-mode-badge-42')).toHaveTextContent('Roblox Only')
    expect(screen.getAllByTestId('timeline-segment-42-0')[0]).toHaveAttribute(
      'title',
      expect.stringContaining('Roblox Only'),
    )
  })

  it('renders Roblox telemetry card on AnalyticsPage when enabled', async () => {
    vi.spyOn(apiClient, 'getEnabledTelemetryApps').mockResolvedValue({
      enabled_telemetry_apps: ['youtube', 'plex', 'roblox'],
      available_telemetry_apps: [...ALL_TELEMETRY_APPS.map((a) => a.key)],
      source: 'ui_override',
    })
    const overview: NetworkOverviewResponse = {
      window: 'today',
      generated_at: '2026-12-19T12:00:00Z',
      es_reachable: true,
      warning: null,
      summary: {
        total_events: 500,
        total_bytes: 120000,
        dns_query_count: 100,
        firewall_event_count: 400,
        allowed_packet_count: 350,
        blocked_packet_count: 50,
      },
      timeline: [],
      top_devices: [],
      top_domains: [],
      top_registered_domains: [],
      top_organizations: [],
      application_usage: [
        {
          app_key: 'roblox',
          display_name: 'Roblox',
          active_minutes: 45,
          event_count: 250,
          dns_queries: 30,
          bytes: 51200,
          last_active_at: '2026-12-19T11:55:00Z',
          top_devices: [
            {
              device_id: 1,
              ipv4_address: '192.168.1.50',
              effective_name: 'Kids Tablet',
              active_minutes: 45,
              event_count: 250,
              dns_queries: 30,
              bytes: 51200,
            },
          ],
        },
      ],
    }
    vi.spyOn(apiClient, 'getNetworkOverview').mockResolvedValue(overview)

    render(
      <QueryClientProvider client={createClient()}>
        <AuthProvider>
          <AnalyticsPage activeTab="analytics" onSelectTab={vi.fn()} />
        </AuthProvider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Roblox')).toBeInTheDocument()
    expect(screen.getByTestId('overview-app-minutes-roblox')).toHaveTextContent('45m')
  })

  it('renders every app policy pill variation strictly from effective_status (BUG-P20-002)', async () => {
    const user = userEvent.setup()
    const basePolicy = {
      app_key: 'roblox',
      display_name: 'Roblox',
      is_enabled: true,
      daily_limit_minutes: 30,
      today_minutes: 45,
      is_quota_reached: true,
      is_manually_blocked: false,
      is_schedule_blocked: false,
      is_quota_bypassed: false,
      is_bonus_active: false,
      effective_status: 'blocked' as const,
      block_reason: 'quota',
    }
    const groups: GroupItem[] = [
      makeGroup({
        id: 21,
        name: 'Quota Hit',
        app_policies: [{ ...basePolicy }],
      }),
      makeGroup({
        id: 22,
        name: 'Quota Override',
        app_policies: [
          {
            ...basePolicy,
            is_quota_bypassed: true,
            effective_status: 'allowed',
            block_reason: null,
          },
        ],
      }),
      makeGroup({
        id: 23,
        name: 'Bonus Active',
        app_policies: [
          {
            ...basePolicy,
            is_bonus_active: true,
            effective_status: 'allowed',
            block_reason: null,
          },
        ],
      }),
      makeGroup({
        id: 24,
        name: 'Manual Disabled',
        app_policies: [
          {
            ...basePolicy,
            is_manually_blocked: true,
            is_bonus_active: true,
            effective_status: 'blocked',
            block_reason: 'manual',
          },
        ],
      }),
    ]
    vi.spyOn(apiClient, 'getDevices').mockResolvedValue({
      devices: [makeDevice()],
      summary: {
        total_devices: 1,
        online_devices: 1,
        blocked_devices: 0,
        protected_devices: 0,
        archived_devices: 0,
      },
      last_synced_at: '2026-12-19T12:00:00Z',
    })
    vi.spyOn(apiClient, 'getGroups').mockResolvedValue({ groups })
    const unblockSpy = vi.spyOn(apiClient, 'unblockGroupApp').mockResolvedValue({
      group: groups[1],
      action: 'app_unblock',
      affected_device_ids: [1],
      affected_ips: ['192.168.1.50'],
      skipped_protected_names: [],
      skipped_no_ip_names: [],
      states_killed_ips: [],
      warnings: [],
    })
    const blockSpy = vi.spyOn(apiClient, 'blockGroupApp').mockResolvedValue({
      group: groups[3],
      action: 'app_block',
      affected_device_ids: [1],
      affected_ips: ['192.168.1.50'],
      skipped_protected_names: [],
      skipped_no_ip_names: [],
      states_killed_ips: ['192.168.1.50'],
      warnings: [],
    })

    render(
      <QueryClientProvider client={createClient()}>
        <AuthProvider>
          <DevicesPage activeTab="devices" onSelectTab={vi.fn()} />
        </AuthProvider>
      </QueryClientProvider>,
    )

    // Quota hit -> Quota Reached + Enable
    expect(await screen.findByTestId('group-app-pill-21-roblox')).toHaveTextContent('Quota Reached')
    expect(screen.getByTestId('group-app-toggle-21-roblox')).toHaveTextContent('Enable')
    await user.click(screen.getByTestId('group-app-toggle-21-roblox'))
    await waitFor(() => expect(unblockSpy).toHaveBeenCalledWith(21, 'roblox'))

    // Override -> Override + Disable
    expect(screen.getByTestId('group-app-pill-22-roblox')).toHaveTextContent('Override')
    expect(screen.getByTestId('group-app-toggle-22-roblox')).toHaveTextContent('Disable')

    // Bonus active -> Bonus + Disable (clicking selectively disables Roblox)
    expect(screen.getByTestId('group-app-pill-23-roblox')).toHaveTextContent('Bonus')
    expect(screen.getByTestId('group-app-toggle-23-roblox')).toHaveTextContent('Disable')
    await user.click(screen.getByTestId('group-app-toggle-23-roblox'))
    await waitFor(() => expect(blockSpy).toHaveBeenCalledWith(23, 'roblox'))

    // Manual disabled during Bonus -> Disabled + Enable
    expect(screen.getByTestId('group-app-pill-24-roblox')).toHaveTextContent('Disabled')
    expect(screen.getByTestId('group-app-toggle-24-roblox')).toHaveTextContent('Enable')
  })

  it('shows centered processing modal while canceling a timer and hides when complete (FB-P20-002)', async () => {
    const user = userEvent.setup()
    const onCancelTimer = vi.fn()
    const override = {
      id: 99,
      target_type: 'group' as const,
      target_id: 10,
      target_name: 'Kids Profiles',
      mode: 'bonus' as const,
      duration_minutes: 20,
      remaining_seconds: 1200,
      expires_at: new Date(Date.now() + 20 * 60_000).toISOString(),
      created_at: new Date().toISOString(),
      created_by: 'admin',
      reason: '',
      is_active: true,
    }

    const { rerender } = render(
      <TimerPopoverMenu
        targetType="group"
        targetId={10}
        targetName="Kids Profiles"
        activeOverride={override}
        isPending={false}
        onStartTimer={vi.fn()}
        onCancelTimer={onCancelTimer}
      />,
    )

    expect(screen.queryByTestId('timer-processing-modal')).not.toBeInTheDocument()
    await user.click(screen.getByTestId('cancel-timer-group-10'))
    expect(onCancelTimer).toHaveBeenCalledWith(99)

    rerender(
      <TimerPopoverMenu
        targetType="group"
        targetId={10}
        targetName="Kids Profiles"
        activeOverride={override}
        isPending={true}
        onStartTimer={vi.fn()}
        onCancelTimer={onCancelTimer}
      />,
    )
    expect(screen.getByTestId('timer-processing-modal')).toHaveTextContent(
      'Canceling timer for Kids Profiles...',
    )

    rerender(
      <TimerPopoverMenu
        targetType="group"
        targetId={10}
        targetName="Kids Profiles"
        activeOverride={null}
        isPending={false}
        onStartTimer={vi.fn()}
        onCancelTimer={onCancelTimer}
      />,
    )
    expect(screen.queryByTestId('timer-processing-modal')).not.toBeInTheDocument()
  })
})
