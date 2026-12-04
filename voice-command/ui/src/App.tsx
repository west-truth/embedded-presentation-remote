import { useState } from 'react';
import { Badge } from '@astryxdesign/core/Badge';
import { Banner } from '@astryxdesign/core/Banner';
import { Button } from '@astryxdesign/core/Button';
import { Card } from '@astryxdesign/core/Card';
import { Divider } from '@astryxdesign/core/Divider';
import { Icon } from '@astryxdesign/core/Icon';
import { TextInput } from '@astryxdesign/core/TextInput';
import { Theme } from '@astryxdesign/core/theme';
import { neutralTheme } from '@astryxdesign/theme-neutral/built';
import { useActions, useDashboard } from './api';
import type { DashboardState, Perform, RemoteEvent, ToolSpec } from './api';
import { CalibrationPanel, ControlsPanel, Section, SettingsPanel } from './Panels';

const sources: Record<string, string> = {
  button: 'GPIO 버튼', voice: '마이크 음성', text: '텍스트 입력', manual: '수동 조작',
};

function selectedTool(id: number | undefined, name: string | undefined) {
  return id ? `[#${id}] ${name}` : name === 'none' ? '실행할 명령 없음' : '';
}

function micDetail(mic: NonNullable<DashboardState['mic_stats']>) {
  const longest = mic.max_run_ms != null ? ` (최장 ${mic.max_run_ms}ms)` : '';
  return `피크 ${mic.peak_percent}% · AC 활성 ${mic.active_windows}/${mic.total_windows}창${longest}`;
}

function sttDetail(stt: NonNullable<DashboardState['last_stt']>) {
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

function Stage({ index, title, tech, icon, value, detail }: {
  index: number; title: string; tech: string; icon: 'microphone' | 'arrowsUpDown' | 'search' | 'wrench';
  value?: string; detail?: string;
}) {
  return (
    <div className={`stage stage-${index}`}>
      <div className="stage-top">
        <span className="stage-icon"><Icon icon={icon} size="md" /></span>
        <span className="stage-index">0{index}</span>
      </div>
      <h3>{title}</h3>
      <p className="stage-tech">{tech}</p>
      <p className={`stage-value${value ? '' : ' stage-empty'}`}>{value || '대기 중'}</p>
      {detail && <p className="stage-detail">{detail}</p>}
    </div>
  );
}

function Pipeline({ state, tools, connected, pending, perform }: {
  state: DashboardState; tools: ToolSpec[]; connected: boolean; pending: boolean; perform: Perform;
}) {
  const [text, setText] = useState('');
  const input = state.last_input;
  const mic = state.mic_stats;
  const stt = state.last_stt;
  const decision = state.last_decision;
  const tool = state.last_tool;
  const kind = tools.find((spec) => spec.id === tool?.tool_id)?.kind;
  const system2ms = tool?.details?.raw_calls?.[0]?.ms;
  const inputText = input?.text ?? input?.tool_name ??
    (input?.status === 'recording' ? '녹음 중' : input?.status === 'discarded' ? '녹음 건너뜀' : '녹음 완료');

  return (
    <Card className="pipeline" padding={0}>
      <div className="pipeline-heading">
        <h2>실시간 파이프라인</h2>
        <span className="connection"><i className={connected ? 'online' : ''} />
          {connected ? '실시간 연결' : '서버 연결 중'}
        </span>
      </div>
      <div className="stages" aria-label="명령 처리 흐름">
        <Stage index={1} icon="microphone" title="Input" tech="버튼 · USB 20ms"
          value={input ? `${sources[input.source] ?? input.source} · ${inputText}` : undefined}
          detail={mic ? micDetail(mic) : undefined} />
        <Stage index={2} icon="arrowsUpDown" title="STT" tech="Sherpa-ONNX"
          value={stt?.text || stt?.skipped}
          detail={stt ? sttDetail(stt) : undefined} />
        <Stage index={3} icon="search" title="Decision" tech="System 1 · Gemini Decision"
          value={decision?.error || selectedTool(decision?.tool_id, decision?.tool_name)}
          detail={decision?.latency_ms != null ?
            `${decision.latency_ms} ms${decision.param_value != null ? ` · 입력값 ${decision.param_value}` : ''}` : undefined} />
        <Stage index={4} icon="wrench" title="Tool 실행" tech="Code · System 2"
          value={tool?.message}
          detail={tool ? [selectedTool(tool.tool_id, tool.tool_name),
                          kind === 'system2' ? `System 2${system2ms == null ? '' : ` · ${system2ms} ms`}` :
                            kind === 'code' ? 'Code' : '',
                          tool.after_release_ms == null ? '' : `버튼 뗀 뒤 ${tool.after_release_ms} ms`]
                          .filter(Boolean).join(' · ') : undefined} />
      </div>
      <Divider />
      <form className="command-form" onSubmit={(event) => {
        event.preventDefault();
        if (text.trim()) void perform('text', '/api/command/text', { text: text.trim() });
      }}>
        <div className="command-input">
          <TextInput label="텍스트 명령 테스트" value={text} onChange={setText} width="100%"
            placeholder="예: 2분 타이머 맞추고 시작해" hasClear />
        </div>
        <Button label="명령 실행" type="submit" variant="primary" className="primary-action"
          icon={<Icon icon="chevronRight" />} isLoading={pending} isDisabled={!text.trim()} />
      </form>
    </Card>
  );
}

function ToolList({ tools }: { tools: ToolSpec[] }) {
  return (
    <Section title="등록된 도구" icon="viewColumns" action={<Badge label={`${tools.length}개`} variant="purple" />}>
      {tools.length ? (
        <ol className="tool-list" aria-label="등록된 도구 목록" tabIndex={0}>
          {tools.map((tool) => <li key={tool.id}>
            <span className="tool-id">#{tool.id}</span>
            <div className="tool-description">
              <code>{tool.name}</code>
              <p>{tool.description}</p>
            </div>
            <Badge label={tool.kind === 'system2' ? 'System 2' : 'Code'}
              variant={tool.kind === 'system2' ? 'purple' : 'neutral'} />
          </li>)}
        </ol>
      ) : <p className="muted">도구 목록을 불러오는 중입니다.</p>}
    </Section>
  );
}

function logText(event: RemoteEvent) {
  switch (event.type) {
    case 'input': return [sources[event.data.source] ?? event.data.source,
      event.data.text ?? event.data.tool_name ??
      ({ recording: '녹음 중', recorded: '녹음 완료', discarded: '녹음 건너뜀' }[event.data.status ?? ''] ?? '')]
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

const logNames: Partial<Record<RemoteEvent['type'], string>> = {
  input: '입력', stt: 'STT', decision: 'Decision', tool: '실행', mic_stats: '마이크',
  warning: '경고', running: '리모컨', drivers: '드라이버', calibration: '보정',
  config: '설정', timer_event: '타이머',
};
const clock = new Intl.DateTimeFormat('ko-KR', {
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});

function EventLog({ logs }: { logs: RemoteEvent[] }) {
  const entries = logs.filter((event) => event.type in logNames)
    .sort((left, right) => right.timestamp - left.timestamp);
  return (
    <Section title="실시간 이벤트 로그" icon="menu">
      {entries.length ? <ul className="event-list" aria-label="최근 이벤트" tabIndex={0}>
        {entries.map((event, index) => <li key={`${event.timestamp}-${index}`}>
          <time>{clock.format(event.timestamp * 1000)}</time>
          <Badge label={logNames[event.type]} variant={event.type === 'warning' ? 'warning' : 'neutral'} />
          <span>{logText(event)}</span>
        </li>)}
      </ul> : <p className="log-empty muted">아직 이벤트가 없습니다.</p>}
    </Section>
  );
}

function Readiness({ state, loaded }: { state: DashboardState; loaded: boolean }) {
  const { gpio_output, mic_stream_stats } = state.driver_status;
  const items = [
    { label: 'GPIO 드라이버', ok: gpio_output, waiting: '미연결' },
    { label: 'USB 마이크 드라이버', ok: mic_stream_stats, waiting: '미연결' },
    { label: 'Gemini API 키', ok: state.api_key_configured, waiting: '미설정' },
    { label: 'STT 모델', ok: state.stt_model_ready, waiting: '모델 없음' },
    { label: 'Silero VAD 모델', ok: state.vad_model_ready, waiting: '에너지 감지' },
    { label: 'MuPDF 창', ok: state.current_page != null, waiting: '미연결' },
  ];
  return <ul className="readiness" aria-label="시스템 준비 상태">
    {items.map(({ label, ok, waiting }) => <li key={label}>
      <span>{label}</span>
      <Badge label={loaded ? ok ? '준비' : waiting : '확인 중'} variant={ok ? 'success' : 'neutral'} />
    </li>)}
  </ul>;
}

function savedMode(): 'light' | 'dark' {
  try {
    return localStorage.getItem('voice-command-mode') === 'dark' ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

export function App() {
  const { state, tools, connected, loaded, logs, refresh } = useDashboard();
  const { pending, notice, dismiss, perform } = useActions(refresh);
  const [mode, setMode] = useState(savedMode);

  function toggleTheme() {
    const next = mode === 'light' ? 'dark' : 'light';
    setMode(next);
    try {
      localStorage.setItem('voice-command-mode', next);
    } catch {
      // 테마 전환은 저장소를 사용할 수 없는 브라우저에서도 적용한다.
    }
  }

  return (
    <Theme theme={neutralTheme} mode={mode}>
      <div className="app-shell">
        <header className="top-bar">
          <div className="top-inner">
            <div className="brand">
              <span className="brand-icon"><Icon icon="microphone" size="lg" /></span>
              <div><h1>Voice Command</h1><p>발표 리모컨</p></div>
            </div>
            <div className="top-actions">
              <Badge label={state.running ? '리모컨 실행 중' : '리모컨 중지됨'}
                variant={state.running ? 'success' : 'neutral'} />
              <Button label={state.running ? '리모컨 중지' : '리모컨 시작'} size="lg"
                variant={state.running ? 'secondary' : 'primary'}
                className={state.running ? '' : 'primary-action'}
                isLoading={pending.has('remote')} isDisabled={!loaded || state.calibration.status === 'running'}
                onClick={() => void perform('remote', state.running ? '/api/remote/stop' : '/api/remote/start')} />
              <Button label={mode === 'light' ? '다크 테마' : '라이트 테마'} size="lg" variant="ghost"
                onClick={toggleTheme} />
            </div>
          </div>
        </header>
        <main className="dashboard">
          <Readiness state={state} loaded={loaded} />
          <Pipeline state={state} tools={tools} connected={connected} perform={perform} pending={pending.has('text')} />
          <div className="workspace">
            <div className="column">
              <SettingsPanel state={state} perform={perform} pending={pending} />
              <CalibrationPanel state={state} perform={perform} pending={pending} />
              <ControlsPanel state={state} perform={perform} pending={pending} />
            </div>
            <div className="column">
              <ToolList tools={tools} />
              <EventLog logs={logs} />
            </div>
          </div>
        </main>
        {notice && <div className="feedback" role={notice.ok ? 'status' : undefined}>
          <Banner key={notice.message} status={notice.ok ? 'success' : 'error'} title={notice.message}
            role={notice.ok ? undefined : 'alert'} isDismissable onDismiss={dismiss} dismissLabel="알림 닫기" />
        </div>}
      </div>
    </Theme>
  );
}
