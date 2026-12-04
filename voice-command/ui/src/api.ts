import { useCallback, useEffect, useRef, useState } from 'react';

export interface Settings {
  pdf_path: string | null;
  alsa_device: string;
  timer_led_pin: number;
  stt_threads: number;
  model_dir: string | null;
  api_key_configured: boolean;
  api_key_masked: string | null;
}

export interface ToolSpec {
  id: number;
  name: string;
  kind: 'code' | 'system2';
  description: string;
  param_field: 'page' | 'duration' | null;
  needs_pdf: boolean;
}

export interface Timer {
  state: 'IDLE' | 'PAUSED' | 'RUNNING' | 'FINISHED';
  remaining_seconds: number;
  duration_seconds: number;
}

export interface TimerLed {
  pin: number;
  level: number;
  mode_name: string;
}

export interface CalibrationResult {
  ok: boolean;
  message: string;
  gain_db: number | null;
  peak_dbfs: number | null;
  energy_threshold: number | null;
  threshold_applied: boolean;
}

interface Calibration {
  status: 'idle' | 'running' | 'success' | 'error';
  logs: string[];
  result: CalibrationResult | null;
}

interface MicStats {
  active_windows: number;
  total_windows: number;
  clip_windows: number;
  peak_percent: number;
  max_run_windows: number | null;
  max_run_ms: number | null;
}

interface Input {
  source: string;
  status?: string;
  text?: string;
  tool_name?: string;
}

interface STT {
  text: string;
  latency_ms?: number;
  skipped?: string;
  vad_method?: 'silero_vad' | 'energy_fallback';
  speech_ms?: number;
  cropped_ms?: number;
  total_ms?: number;
}

interface Decision {
  tool_id?: number;
  tool_name?: string;
  param_value?: number | null;
  latency_ms?: number;
  message?: string;
  error?: string;
}

interface ToolResult {
  ok: boolean;
  tool_name: string;
  tool_id: number;
  message: string;
  value?: number | null;
  after_release_ms?: number;
  details?: { timer?: Timer; raw_calls?: Array<{ ms?: number }> };
}

interface Presentation {
  pdf: string | null;
  window_id: string | null;
  current_page: number | null;
  page_count: number;
}

interface Drivers {
  gpio_output: boolean;
  mic_stream_stats: boolean;
  mic_check_stats: boolean;
}

type EventName = keyof EventData;

interface EventData {
  input: Input;
  stt: STT;
  decision: Decision;
  tool: ToolResult;
  mic_stats: MicStats | null;
  timer: Timer & { led: TimerLed | null };
  drivers: Drivers;
  running: { running: boolean };
  warning: { message: string };
  calibration: { status: Calibration['status']; started?: boolean; message?: string; result?: CalibrationResult };
  config: Partial<Settings> & { presentation?: Presentation };
  timer_event: { event: string };
}

export type RemoteEvent = { [Name in EventName]: {
  type: Name;
  timestamp: number;
  data: EventData[Name];
} }[EventName];

export interface DashboardState extends Settings, Presentation {
  running: boolean;
  stt_model_ready: boolean;
  vad_model_ready: boolean;
  timer: Timer;
  timer_led: TimerLed | null;
  driver_status: Drivers;
  calibration: Calibration;
  mic_stats: MicStats | null;
  last_input: Input | null;
  last_stt: STT | null;
  last_decision: Decision | null;
  last_tool: ToolResult | null;
  recent_logs: RemoteEvent[];
  platform: string;
}

const initialState: DashboardState = {
  running: false, stt_model_ready: false, vad_model_ready: false, pdf_path: null, model_dir: null,
  alsa_device: 'plughw:CARD=Device,DEV=0', timer_led_pin: 23, stt_threads: 2,
  api_key_configured: false, api_key_masked: null, pdf: null, window_id: null,
  current_page: null, page_count: 0, timer_led: null, platform: '',
  timer: { state: 'IDLE', remaining_seconds: 0, duration_seconds: 0 },
  driver_status: { gpio_output: false, mic_stream_stats: false, mic_check_stats: false },
  calibration: { status: 'idle', logs: [], result: null },
  mic_stats: null, last_input: null, last_stt: null, last_decision: null, last_tool: null,
  recent_logs: [],
};

const eventNames: EventName[] = [
  'input', 'stt', 'decision', 'tool', 'mic_stats', 'timer', 'drivers',
  'running', 'warning', 'calibration', 'config', 'timer_event',
];

function applyEvent(state: DashboardState, event: RemoteEvent): DashboardState {
  switch (event.type) {
    case 'input': return { ...state, last_input: event.data };
    case 'stt': return { ...state, last_stt: event.data };
    case 'decision': return { ...state, last_decision: event.data };
    case 'tool': return { ...state, last_tool: event.data, timer: event.data.details?.timer ?? state.timer };
    case 'mic_stats': return { ...state, mic_stats: event.data };
    case 'timer': return { ...state, timer: event.data, timer_led: event.data.led };
    case 'drivers': return { ...state, driver_status: event.data };
    case 'running': return { ...state, running: event.data.running,
                             timer_led: event.data.running ? state.timer_led : null };
    case 'config': {
      const { presentation, ...settings } = event.data;
      return { ...state, ...settings, ...presentation };
    }
    case 'calibration': {
      const { started, status, message, result } = event.data;
      const logs = started ? [] : state.calibration.logs;
      return { ...state, calibration: { status, logs: message ? [...logs, message].slice(-30) : logs,
                                        result: result ?? (started ? null : state.calibration.result) } };
    }
    default: return state;
  }
}

async function request<T>(endpoint: string, body?: Record<string, unknown>): Promise<T> {
  const response = await fetch(endpoint, body === undefined ? undefined : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.message ?? '서버 요청을 처리하지 못했습니다.');
  return data as T;
}

export function useDashboard() {
  const [state, setState] = useState(initialState);
  const [tools, setTools] = useState<ToolSpec[]>([]);
  const [connected, setConnected] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [logs, setLogs] = useState<RemoteEvent[]>([]);
  const latestRequest = useRef(0);

  const refresh = useCallback(async () => {
    const id = ++latestRequest.current;
    const snapshot = await request<DashboardState>('/api/state');
    if (id === latestRequest.current) {
      setState(snapshot);
      setLogs(snapshot.recent_logs);
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    let active = true;
    const refreshQuietly = () => { void refresh().catch(() => {}); };
    const refreshTools = () => {
      void request<ToolSpec[]>('/api/tools').then((items) => { if (active) setTools(items); }).catch(() => {});
    };
    const stream = new EventSource('/api/events');
    stream.onopen = () => { setConnected(true); refreshQuietly(); refreshTools(); };
    stream.onerror = () => setConnected(false);
    const onEvent = (message: MessageEvent<string>) => {
      const event = JSON.parse(message.data) as RemoteEvent;
      setState((previous) => applyEvent(previous, event));
      if (event.type !== 'timer') setLogs((previous) => [...previous.slice(-49), event]);
    };
    for (const name of eventNames) stream.addEventListener(name, onEvent);
    refreshQuietly();
    refreshTools();
    const timer = window.setInterval(refreshQuietly, 4500);
    return () => {
      active = false;
      latestRequest.current++;
      stream.close();
      window.clearInterval(timer);
    };
  }, [refresh]);

  return { state, tools, connected, loaded, logs, refresh };
}

export type Perform = (action: string, endpoint: string, body?: Record<string, unknown>,
                       success?: string) => Promise<boolean>;

export function useActions(refresh: () => Promise<void>) {
  const [pending, setPending] = useState<Set<string>>(new Set());
  const [notice, setNotice] = useState<{ ok: boolean; message: string } | null>(null);
  const inFlight = useRef(new Set<string>());

  const perform: Perform = async (action, endpoint, body = {}, success) => {
    if (inFlight.current.has(action)) return false;
    inFlight.current.add(action);
    setPending(new Set(inFlight.current));
    try {
      const result = await request<{ ok: boolean; message?: string }>(endpoint, body);
      if (!result.ok || success) setNotice({ ok: result.ok, message: result.ok ? success! : result.message ?? '실행하지 못했습니다.' });
      await refresh().catch(() => {});
      return result.ok;
    } catch (error) {
      setNotice({ ok: false, message: error instanceof Error ? error.message : '연결을 확인하세요.' });
      return false;
    } finally {
      inFlight.current.delete(action);
      setPending(new Set(inFlight.current));
    }
  };

  return { pending, notice, dismiss: () => setNotice(null), perform };
}
