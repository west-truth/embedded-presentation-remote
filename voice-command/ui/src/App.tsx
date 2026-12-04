import { useEffect, useMemo, useState } from 'react';
import { Banner } from '@astryxdesign/core/Banner';
import { Button } from '@astryxdesign/core/Button';
import { SegmentedControl, SegmentedControlItem } from '@astryxdesign/core/SegmentedControl';
import { StatusDot } from '@astryxdesign/core/StatusDot';
import type { StatusDotVariant } from '@astryxdesign/core/StatusDot';
import { Tab, TabList } from '@astryxdesign/core/TabList';
import { Text } from '@astryxdesign/core/Text';
import { Tooltip } from '@astryxdesign/core/Tooltip';
import { Theme } from '@astryxdesign/core/theme';
import { neutralTheme } from '@astryxdesign/theme-neutral/built';
import { useActions, useDashboard } from './api';
import type { DashboardState } from './api';
import { EventLogPanel, PipelinePanel, TimerPanel } from './Console';
import { clock } from './format';
import { CalibrationPanel, HardwarePanel } from './Hardware';
import { SettingsPanel, ToolsPanel } from './Settings';

type Mode = 'light' | 'dark';
type View = 'console' | 'hardware' | 'settings';

function savedMode(): Mode {
  try {
    return localStorage.getItem('voice-command-mode') === 'dark' ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

function Readiness({ state, loaded }: { state: DashboardState; loaded: boolean }) {
  const { gpio_output, mic_stream_stats } = state.driver_status;
  const items: Array<{ label: string; ok: boolean; missing: string; miss: StatusDotVariant }> = [
    { label: 'GPIO', ok: gpio_output, missing: 'GPIO 출력 드라이버 미연결', miss: 'error' },
    { label: 'USB 마이크', ok: mic_stream_stats, missing: 'Mic Stream Stats 드라이버 미연결', miss: 'error' },
    { label: 'Gemini', ok: state.api_key_configured, missing: 'API 키 미설정', miss: 'warning' },
    { label: 'STT', ok: state.stt_model_ready, missing: 'Sherpa-ONNX 모델 없음', miss: 'error' },
    { label: 'Silero VAD', ok: state.vad_model_ready, missing: '에너지 감지로 대체', miss: 'warning' },
    { label: 'MuPDF', ok: state.current_page != null, missing: 'PDF 창 미연결', miss: 'neutral' },
  ];
  return (
    <ul className="readiness" aria-label="하드웨어 준비 상태">
      {items.map(({ label, ok, missing, miss }) => {
        const detail = !loaded ? '확인 중' : ok ? '준비됨' : missing;
        return (
          <li key={label}>
            <Tooltip content={`${label} · ${detail}`}>
              <span className="ready-item">
                <StatusDot variant={!loaded ? 'neutral' : ok ? 'success' : miss} label={`${label} ${detail}`} />
                <span>{label}</span>
              </span>
            </Tooltip>
          </li>
        );
      })}
    </ul>
  );
}

export function App() {
  const { state, tools, connected, loaded, logs, refresh } = useDashboard();
  const { pending, notice, dismiss, perform } = useActions(refresh);
  const [mode, setMode] = useState<Mode>(savedMode);
  const [view, setView] = useState<View>('console');
  const [wasConnected, setWasConnected] = useState(false);
  const [dismissedWarning, setDismissedWarning] = useState(0);

  useEffect(() => { if (connected) setWasConnected(true); }, [connected]);

  useEffect(() => {
    if (!notice?.ok) return;
    // dismiss는 매 렌더마다 새로 만들어지므로 알림이 바뀔 때만 타이머를 다시 건다.
    const timer = window.setTimeout(dismiss, 4000);
    return () => window.clearTimeout(timer);
  }, [notice]); // eslint-disable-line react-hooks/exhaustive-deps

  const warning = useMemo(() => {
    let latest: { timestamp: number; message: string } | null = null;
    for (const event of logs) {
      if (event.type === 'warning' && (!latest || event.timestamp >= latest.timestamp)) {
        latest = { timestamp: event.timestamp, message: event.data.message };
      }
    }
    return latest && latest.timestamp > dismissedWarning ? latest : null;
  }, [logs, dismissedWarning]);

  function changeMode(next: string) {
    const value: Mode = next === 'dark' ? 'dark' : 'light';
    setMode(value);
    try {
      localStorage.setItem('voice-command-mode', value);
    } catch {
      // 저장소를 쓸 수 없는 브라우저에서도 테마 전환은 적용한다.
    }
  }

  const calibrating = state.calibration.status === 'running';

  return (
    <Theme theme={neutralTheme} mode={mode}>
      <div className="app">
        <header className="topbar">
          <div className="page topbar-main">
            <div className="brand">
              <h1>Voice Command</h1>
              <Text type="supporting" color="secondary">발표 리모컨 콘솔</Text>
            </div>
            <div className="topbar-status">
              <span className="inline-status">
                <StatusDot variant={state.running ? 'success' : 'neutral'} isPulsing={state.running}
                  label={state.running ? '리모컨 실행 중' : '리모컨 중지됨'} />
                <Text weight="medium">{state.running ? '리모컨 실행 중' : '리모컨 중지됨'}</Text>
              </span>
              <span className="inline-status">
                <StatusDot variant={connected ? 'success' : 'warning'} label={connected ? '서버 연결됨' : '서버 연결 중'} />
                <Text type="supporting" color="secondary">{connected ? '서버 연결됨' : '서버 연결 중'}</Text>
              </span>
            </div>
            <div className="topbar-actions">
              <SegmentedControl label="화면 테마" value={mode} onChange={changeMode} size="sm">
                <SegmentedControlItem value="light" label="라이트" />
                <SegmentedControlItem value="dark" label="다크" />
              </SegmentedControl>
              <Button label={state.running ? '리모컨 중지' : '리모컨 시작'}
                variant={state.running ? 'secondary' : 'primary'}
                isLoading={pending.has('remote')} isDisabled={!loaded || calibrating}
                onClick={() => void perform('remote', state.running ? '/api/remote/stop' : '/api/remote/start')} />
            </div>
          </div>
          <div className="page topbar-nav">
            <TabList value={view} onChange={(next) => setView(next as View)} role="tablist" size="md">
              <Tab value="console" label="실시간 콘솔" panelId="panel-console" />
              <Tab value="hardware" label="마이크 보정 · 하드웨어" panelId="panel-hardware" />
              <Tab value="settings" label="환경 설정 · 도구" panelId="panel-settings"
                endContent={tools.length ? <Text type="supporting" color="secondary" hasTabularNumbers>
                  {tools.length}</Text> : undefined} />
            </TabList>
            <Readiness state={state} loaded={loaded} />
          </div>
        </header>

        <main className="page main">
          {(warning || (notice && !notice.ok) || (wasConnected && !connected)) && <div className="alerts">
            {wasConnected && !connected && <Banner status="warning" title="서버와 연결이 끊겼습니다"
              description="실시간 이벤트를 자동으로 다시 연결하는 중입니다." />}
            {notice && !notice.ok && <Banner key={notice.message} status="error" title={notice.message} role="alert"
              isDismissable onDismiss={dismiss} dismissLabel="알림 닫기" />}
            {warning && <Banner status="warning" title={warning.message}
              description={`${clock.format(warning.timestamp * 1000)} 서버 경고`}
              isDismissable onDismiss={() => setDismissedWarning(warning.timestamp)} dismissLabel="경고 닫기" />}
          </div>}

          <section id="panel-console" role="tabpanel" aria-label="실시간 콘솔" hidden={view !== 'console'}
            className="view view-console">
            <TimerPanel state={state} perform={perform} pending={pending} />
            <PipelinePanel state={state} tools={tools} connected={connected} perform={perform}
              pending={pending.has('text')} />
            <EventLogPanel logs={logs} />
          </section>
          <section id="panel-hardware" role="tabpanel" aria-label="마이크 보정 · 하드웨어"
            hidden={view !== 'hardware'} className="view view-split">
            <CalibrationPanel state={state} perform={perform} pending={pending} />
            <HardwarePanel state={state} perform={perform} pending={pending} />
          </section>
          <section id="panel-settings" role="tabpanel" aria-label="환경 설정 · 도구"
            hidden={view !== 'settings'} className="view view-settings">
            <SettingsPanel state={state} perform={perform} pending={pending} />
            <ToolsPanel tools={tools} />
          </section>
        </main>

        {notice?.ok && <div className="toast" role="status">
          <Banner key={notice.message} status="success" title={notice.message} elevation="med"
            isDismissable onDismiss={dismiss} dismissLabel="알림 닫기" />
        </div>}
      </div>
    </Theme>
  );
}
