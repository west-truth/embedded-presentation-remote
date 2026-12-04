import type { DashboardState, RemoteEvent } from './api';

export const sources: Record<string, string> = {
  button: 'GPIO 버튼', voice: '마이크 음성', text: '텍스트 입력', manual: '수동 조작',
};

export function selectedTool(id: number | undefined, name: string | undefined) {
  return id ? `#${id} ${name}` : name === 'none' ? '실행할 명령 없음' : '';
}

export function micDetail(mic: NonNullable<DashboardState['mic_stats']>) {
  const longest = mic.max_run_ms != null ? ` · 최장 ${mic.max_run_ms}ms` : '';
  return `피크 ${mic.peak_percent}% · AC 활성 ${mic.active_windows}/${mic.total_windows}창${longest}`;
}

export function sttDetail(stt: NonNullable<DashboardState['last_stt']>) {
  const timing: string[] = [];
  if (stt.vad_method && stt.speech_ms != null) {
    const method = stt.vad_method === 'silero_vad' ? 'Silero' : '에너지';
    const crop = stt.cropped_ms != null ? ` → 크롭 ${stt.cropped_ms}ms` : '';
    const total = stt.cropped_ms == null && stt.total_ms != null ? ` / 전체 ${stt.total_ms}ms` : '';
    timing.push(`VAD(${method}) ${stt.speech_ms}ms${crop}${total}`);
  }
  if (stt.latency_ms != null) timing.push(`받아쓰기 ${stt.latency_ms}ms`);
  return timing.join(' · ');
}

const inputStatus: Record<string, string> = { recording: '녹음 중', recorded: '녹음 완료', discarded: '녹음 건너뜀' };

export function inputText(input: NonNullable<DashboardState['last_input']>) {
  return input.text ?? input.tool_name ?? inputStatus[input.status ?? ''] ?? '';
}

export function logText(event: RemoteEvent) {
  switch (event.type) {
    case 'input': return [sources[event.data.source] ?? event.data.source, inputText(event.data)]
      .filter(Boolean).join(' · ');
    case 'stt': return [event.data.text || event.data.skipped || '인식된 음성 없음', sttDetail(event.data)]
      .filter(Boolean).join(' · ');
    case 'decision': return event.data.error || selectedTool(event.data.tool_id, event.data.tool_name);
    case 'tool': return `${event.data.tool_name} · ${event.data.message}`;
    case 'mic_stats': return event.data ? micDetail(event.data) : '이번 녹음의 커널 통계 없음';
    case 'warning': return event.data.message;
    case 'running': return event.data.running ? '리모컨 시작' : '리모컨 중지';
    case 'drivers': return 'GPIO 및 USB 마이크 드라이버 확인';
    case 'calibration': return event.data.message || event.data.result?.message || '마이크 보정 시작';
    case 'config': return event.data.presentation ? 'MuPDF 창 연결' : '환경 설정 업데이트';
    case 'timer_event': return event.data.event === 'FINISHED' ? '발표 시간 종료' :
      event.data.event === 'IDLE_RESET' ? '대기 상태로 초기화' : `남은 시간 ${event.data.event.split('_')[1]}초`;
    default: return '';
  }
}

export const logNames: Partial<Record<RemoteEvent['type'], string>> = {
  input: '입력', stt: 'STT', decision: 'Decision', tool: '실행', mic_stats: '마이크',
  warning: '경고', running: '리모컨', drivers: '드라이버', calibration: '보정',
  config: '설정', timer_event: '타이머',
};

export const clock = new Intl.DateTimeFormat('ko-KR', {
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});

export function mmss(totalSeconds: number) {
  return [Math.floor(totalSeconds / 60), totalSeconds % 60]
    .map((unit) => String(unit).padStart(2, '0')).join(':');
}
