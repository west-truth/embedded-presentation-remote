import { Badge } from '@astryxdesign/core/Badge';
import { Button } from '@astryxdesign/core/Button';
import { Code } from '@astryxdesign/core/Code';
import { Divider } from '@astryxdesign/core/Divider';
import { MetadataList, MetadataListItem } from '@astryxdesign/core/MetadataList';
import { ProgressBar } from '@astryxdesign/core/ProgressBar';
import { StatusDot } from '@astryxdesign/core/StatusDot';
import { Text } from '@astryxdesign/core/Text';
import { Panel, Subhead } from './Panel';
import type { PanelProps } from './Panel';

const calibrationStatus = {
  idle: { label: '대기', variant: 'neutral' },
  running: { label: '측정 중', variant: 'info' },
  error: { label: '오류', variant: 'error' },
} as const;

function Value({ children }: { children: string }) {
  return <Text weight="semibold" hasTabularNumbers>{children}</Text>;
}

export function CalibrationPanel({ state, pending, perform }: PanelProps) {
  const { status, logs, result } = state.calibration;
  const applied = Boolean(result?.threshold_applied);
  const badge = status === 'success'
    ? { label: applied ? '완료' : '게인 보정 완료', variant: applied ? 'success' : 'warning' } as const
    : calibrationStatus[status];
  const running = status === 'running';
  const lines = result && logs.at(-1) !== result.message ? [...logs, result.message] : logs;

  return (
    <Panel title="마이크 5초 자동 보정" className="calibration-panel"
      meta={<Badge label={badge.label} variant={badge.variant} />}>
      <Text type="supporting" color="secondary" display="block">
        첫 1초는 조용히 기다리고, 안내가 나오면 평소 거리에서 한 문장을 말하세요.
        측정이 끝나면 ALSA 게인과 커널 AC 임계치를 자동으로 맞춥니다.
      </Text>
      <div className="row row-center">
        <Button label="보정 시작" variant="primary" isDisabled={state.running}
          isLoading={pending.has('calibration') || running}
          onClick={() => void perform('calibration', '/api/calibrate/start')} />
        <div className="grow">
          <ProgressBar label="보정 진행" isLabelHidden isIndeterminate={running}
            value={status === 'idle' ? 0 : 100}
            variant={status === 'error' ? 'error' : status === 'success' ? (applied ? 'success' : 'warning') : 'accent'} />
        </div>
      </div>
      {state.running && <Text type="supporting" color="secondary" display="block">
        리모컨이 마이크를 사용 중입니다. 리모컨을 중지한 뒤 보정하세요.
      </Text>}

      <MetadataList columns={3} label={{ position: 'top' }}>
        <MetadataListItem label="게인">
          <Value>{result?.gain_db != null ? `${result.gain_db.toFixed(2)} dB` : '—'}</Value>
        </MetadataListItem>
        <MetadataListItem label="발화 피크 (AC)">
          <Value>{result?.peak_dbfs != null ? `${result.peak_dbfs.toFixed(1)} dBFS` : '—'}</Value>
        </MetadataListItem>
        <MetadataListItem label="커널 임계치">
          <span className="value-with-badge">
            <Value>{result?.energy_threshold?.toLocaleString('ko-KR') ?? '—'}</Value>
            {result?.ok && <Badge label={applied ? '커널 적용' : '적용 실패'} variant={applied ? 'success' : 'warning'} />}
          </span>
        </MetadataListItem>
      </MetadataList>

      <Subhead title="보정 로그" />
      <div className="mono-log" aria-live="polite" tabIndex={0}>
        {lines.length ? lines.map((message, index) => <p key={index}>
          <span className="mono-index">{String(index + 1).padStart(2, '0')}</span>{message}
        </p>) : <p className="mono-empty">보정을 시작하면 측정 과정이 여기에 표시됩니다.</p>}
      </div>
    </Panel>
  );
}

function Ready({ ok, yes, no, warn = false }: { ok: boolean; yes: string; no: string; warn?: boolean }) {
  return (
    <span className="inline-status">
      <StatusDot variant={ok ? 'success' : warn ? 'warning' : 'error'} label={ok ? yes : no} />
      <Text>{ok ? yes : no}</Text>
    </span>
  );
}

export function HardwarePanel({ state, pending, perform }: PanelProps) {
  const { gpio_output, mic_stream_stats } = state.driver_status;
  const mic = state.mic_stats;
  const ledBusy = state.running;

  return (
    <Panel title="커널 드라이버 · 장치" className="hardware-panel"
      action={<Button label="드라이버 새로고침" size="sm" variant="ghost" isLoading={pending.has('drivers')}
        onClick={() => void perform('drivers', '/api/drivers/check')} />}>
      <MetadataList label={{ position: 'start', width: 168 }}>
        <MetadataListItem label="GPIO 출력">
          <span className="value-with-badge">
            <Ready ok={gpio_output} yes="로드됨" no="없음" />
            <Code color="secondary">/dev/mygpio_output</Code>
          </span>
        </MetadataListItem>
        <MetadataListItem label="USB Mic Stream Stats">
          <Ready ok={mic_stream_stats} yes="로드됨" no="없음" />
        </MetadataListItem>
        <MetadataListItem label="STT 모델">
          <Ready ok={state.stt_model_ready} yes="Sherpa-ONNX 준비" no="모델 없음" />
        </MetadataListItem>
        <MetadataListItem label="VAD">
          <Ready ok={state.vad_model_ready} yes="Silero VAD" no="에너지 감지로 대체" warn />
        </MetadataListItem>
        <MetadataListItem label="ALSA 장치">
          <Code>{state.alsa_device}</Code>
        </MetadataListItem>
      </MetadataList>

      <Divider />
      <Subhead title="최근 녹음 커널 통계">
        <Text type="supporting" color="secondary">USB 20ms 창 기준</Text>
      </Subhead>
      <MetadataList columns={4} label={{ position: 'top' }}>
        <MetadataListItem label="피크"><Value>{mic ? `${mic.peak_percent}%` : '—'}</Value></MetadataListItem>
        <MetadataListItem label="AC 활성 창">
          <Value>{mic ? `${mic.active_windows} / ${mic.total_windows}` : '—'}</Value>
        </MetadataListItem>
        <MetadataListItem label="클리핑 창"><Value>{mic ? String(mic.clip_windows) : '—'}</Value></MetadataListItem>
        <MetadataListItem label="최장 연속 발화">
          <Value>{mic?.max_run_ms != null ? `${mic.max_run_ms}ms` : '—'}</Value>
        </MetadataListItem>
      </MetadataList>

      <Divider />
      <Subhead title="LED 점검">
        <Text type="supporting" color="secondary">2초 동안 켠 뒤 끕니다</Text>
      </Subhead>
      <div className="row">
        <Button label="녹음 LED · GPIO18" icon={<StatusDot variant="neutral" label="녹음 LED" />}
          isDisabled={ledBusy} isLoading={pending.has('led18')}
          onClick={() => void perform('led18', '/api/hardware/led-test', { pin: 18 }, '녹음 LED 점검을 마쳤습니다.')} />
        <Button label="타이머 LED · GPIO23" icon={<StatusDot variant="neutral" label="타이머 LED" />}
          isDisabled={ledBusy} isLoading={pending.has('led23')}
          onClick={() => void perform('led23', '/api/hardware/led-test', { pin: 23 }, '타이머 LED 점검을 마쳤습니다.')} />
      </div>
      {ledBusy && <Text type="supporting" color="secondary" display="block">
        리모컨 실행 중에는 LED 점검을 할 수 없습니다.
      </Text>}
    </Panel>
  );
}
