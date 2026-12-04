import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Badge } from '@astryxdesign/core/Badge';
import { Button } from '@astryxdesign/core/Button';
import { Card } from '@astryxdesign/core/Card';
import { Divider } from '@astryxdesign/core/Divider';
import { Icon } from '@astryxdesign/core/Icon';
import { TextInput } from '@astryxdesign/core/TextInput';
import type { DashboardState, Perform } from './api';

type PanelIcon = 'wrench' | 'microphone' | 'clock' | 'viewColumns' | 'menu';
type PanelProps = { state: DashboardState; perform: Perform; pending: Set<string> };

export function Section({ title, icon, action, children }: {
  title: string; icon: PanelIcon; action?: ReactNode; children: ReactNode;
}) {
  return (
    <Card className="panel" padding={0}>
      <div className="panel-heading">
        <div><span className="panel-icon"><Icon icon={icon} /></span><h2>{title}</h2></div>
        {action}
      </div>
      <Divider />
      <div className="panel-body">{children}</div>
    </Card>
  );
}

export function SettingsPanel({ state, pending, perform }: PanelProps) {
  const { pdf_path, alsa_device, timer_led_pin, model_dir, stt_threads } = state;
  const [key, setKey] = useState('');
  const [pdf, setPdf] = useState(pdf_path ?? '');
  const [alsa, setAlsa] = useState(alsa_device);
  const [pin, setPin] = useState(String(timer_led_pin));
  const [model, setModel] = useState(model_dir ?? '');
  const [threads, setThreads] = useState(String(stt_threads));
  const hardwareBusy = state.running || state.calibration.status === 'running';

  useEffect(() => {
    setPdf(pdf_path ?? '');
    setAlsa(alsa_device);
    setPin(String(timer_led_pin));
    setModel(model_dir ?? '');
    setThreads(String(stt_threads));
  }, [pdf_path, alsa_device, timer_led_pin, model_dir, stt_threads]);

  async function saveKey(clear: boolean) {
    const saved = await perform('key', '/api/config', clear ? { clear_api_key: true } : { gemini_api_key: key.trim() },
      clear ? '저장된 Gemini 키를 삭제했습니다.' : 'Gemini 키를 저장했습니다.');
    if (saved) setKey('');
  }

  return (
    <Section title="환경 설정" icon="wrench">
      <form className="form-block" onSubmit={(event) => {
        event.preventDefault();
        if (key.trim()) void saveKey(false);
      }}>
        <TextInput type="password" label="Gemini API 키" value={key} onChange={setKey}
          width="100%" autoComplete="off"
          placeholder={state.api_key_masked ?? '새 API 키 입력'} />
        <div className="button-row">
          <Button label="키 저장" type="submit" isDisabled={!key.trim()} isLoading={pending.has('key')} />
          <Button label="저장된 키 삭제" variant="ghost"
            isDisabled={!state.api_key_configured || pending.has('key')} onClick={() => void saveKey(true)} />
        </div>
      </form>
      <Divider />
      <form className="form-block" onSubmit={(event) => {
        event.preventDefault();
        const updated = hardwareBusy ? { pdf_path: pdf.trim() } : {
          pdf_path: pdf.trim(), alsa_device: alsa, timer_led_pin: pin.trim() ? Number(pin) : null,
          model_dir: model.trim(), stt_threads: threads.trim() ? Number(threads) : null,
        };
        void perform('config', '/api/config', updated, '환경 설정을 저장했습니다.');
      }}>
        <TextInput label="발표 PDF 경로" value={pdf} onChange={setPdf} width="100%"
          placeholder="/home/pi/Documents/presentation.pdf" />
        <div className="button-row">
          <Button label="MuPDF 열기 / 연결" icon={<Icon icon="externalLink" />}
            isLoading={pending.has('pdf')} isDisabled={!pdf.trim()}
            onClick={() => void perform('pdf', '/api/pdf/open', { pdf_path: pdf.trim() }, 'MuPDF 창을 연결했습니다.')} />
          <Button label="창 포커스" variant="ghost" isDisabled={!state.window_id}
            isLoading={pending.has('focus')}
            onClick={() => void perform('focus', '/api/pdf/focus')} />
        </div>
        <div className="fields fields-device">
          <TextInput label="ALSA 장치" value={alsa} onChange={setAlsa} width="100%" isDisabled={hardwareBusy} />
          <TextInput label="타이머 LED 핀" value={pin} onChange={setPin} width="100%"
            inputMode="numeric" isDisabled={hardwareBusy} />
        </div>
        <details className="advanced">
          <summary>STT 모델 설정</summary>
          <div className="fields fields-device">
            <TextInput label="모델 경로" value={model} onChange={setModel} width="100%"
              placeholder="기본 경로 자동 탐색" isDisabled={hardwareBusy} />
            <TextInput label="스레드 수" value={threads} onChange={setThreads} width="100%"
              inputMode="numeric" isDisabled={hardwareBusy} />
          </div>
        </details>
        {hardwareBusy && <p className="muted">장치와 STT 설정은 리모컨과 마이크 보정이 끝난 뒤 변경할 수 있습니다.</p>}
        <div className="button-row"><Button label="환경 설정 저장" type="submit" isLoading={pending.has('config')} /></div>
      </form>
    </Section>
  );
}

export function CalibrationPanel({ state, pending, perform }: PanelProps) {
  const { status, logs, result } = state.calibration;
  const thresholdApplied = result?.threshold_applied;
  const statuses = {
    idle: { label: '대기', variant: 'neutral' },
    running: { label: '측정 중', variant: 'info' },
    success: { label: thresholdApplied ? '완료' : '게인 보정 완료',
               variant: thresholdApplied ? 'success' : 'warning' },
    error: { label: '오류', variant: 'error' },
  } as const;
  const { label, variant } = statuses[status];
  return (
    <Section title="마이크 5초 자동 보정" icon="microphone"
      action={<Badge label={label} variant={variant} />}>
      <p className="muted">첫 1초 동안 조용히 기다리고, 안내가 나오면 평소 거리에서 한 문장을 말하세요.</p>
      <div className="button-row">
        <Button label="마이크 보정 시작" isDisabled={state.running}
          isLoading={pending.has('calibration') || status === 'running'}
          onClick={() => void perform('calibration', '/api/calibrate/start')} />
      </div>
      <div className="metrics">
        <div><span>게인</span><strong>{result?.gain_db != null ? `${result.gain_db.toFixed(2)} dB` : '—'}</strong></div>
        <div><span>발화 피크</span><strong>{result?.peak_dbfs != null ? `${result.peak_dbfs.toFixed(1)} dBFS` : '—'}</strong></div>
        <div><span>커널 임계치</span>
          <strong>{result?.energy_threshold?.toLocaleString('ko-KR') ?? '—'}</strong>
          {result?.ok && <Badge label={thresholdApplied ? '적용됨' : '적용 실패'}
            variant={thresholdApplied ? 'success' : 'warning'} />}
        </div>
      </div>
      {(logs.length > 0 || result) && <div className="calibration-log" aria-live="polite">
        {logs.map((message, index) => <p key={index}>{message}</p>)}
        {result && logs.at(-1) !== result.message && <p>{result.message}</p>}
      </div>}
      <Divider />
      <div className="button-row hardware-tests">
        <Button label="녹색 LED 점검" size="sm" icon={<i className="led-dot green" />}
          isLoading={pending.has('led18')}
          onClick={() => void perform('led18', '/api/hardware/led-test', { pin: 18 }, '녹색 LED 점검을 마쳤습니다.')} />
        <Button label="적색 LED 점검" size="sm" icon={<i className="led-dot red" />}
          isLoading={pending.has('led23')}
          onClick={() => void perform('led23', '/api/hardware/led-test', { pin: 23 }, '적색 LED 점검을 마쳤습니다.')} />
        <Button label="드라이버 새로고침" size="sm" variant="ghost" isLoading={pending.has('drivers')}
          onClick={() => void perform('drivers', '/api/drivers/check')} />
      </div>
    </Section>
  );
}

const timerStates = { IDLE: '대기', PAUSED: '일시정지', RUNNING: '진행 중', FINISHED: '시간 종료' };
const ledModes: Record<string, string> = { MANUAL: '대기', ARMED: '마감 예약', WARN: '1분 경고 점멸',
                                           FINISH: '종료 점멸', DONE: '종료 점멸 완료' };

export function ControlsPanel({ state, pending, perform }: PanelProps) {
  const [minutes, setMinutes] = useState('2');
  const [seconds, setSeconds] = useState('0');
  const [page, setPage] = useState('');
  const { timer, current_page, page_count, timer_led, timer_led_pin } = state;
  const total = Number(minutes || 0) * 60 + Number(seconds || 0);
  const durationValid = /^\d*$/.test(minutes) && /^\d*$/.test(seconds) &&
    Number(seconds) < 60 && total >= 1 && total <= 7200;
  const time = [Math.floor(timer.remaining_seconds / 60), timer.remaining_seconds % 60]
    .map((unit) => String(unit).padStart(2, '0')).join(':');
  const hasPdf = current_page != null;
  const validPage = /^\d+$/.test(page) && Number(page) <= page_count && Number(page) > 0;

  function run(tool_name: string, value?: number) {
    void perform(tool_name, '/api/tool/run', { tool_name, value });
  }

  return (
    <Section title="발표 타이머 및 슬라이드" icon="clock">
      <div className="timer-display">
        <span className="countdown" aria-label="남은 시간">{time}</span>
        <div className="timer-meta">
          <Badge label={timerStates[timer.state]} variant={timer.state === 'RUNNING' ? 'success' : 'neutral'} />
          <span><i className={`led-dot ${timer_led?.level ? 'red' : 'off'}`} />
            {timer_led_pin > 0 ? `GPIO${timer_led_pin} 적색 LED · ${timer_led ?
              ledModes[timer_led.mode_name] ?? timer_led.mode_name : state.running ? '사용 불가' : '리모컨 대기'}` : '적색 LED 꺼짐'}
          </span>
        </div>
      </div>
      <form className="form-block" onSubmit={(event) => {
        event.preventDefault();
        if (durationValid) run('set_timer', total);
      }}>
        <div className="fields">
          <TextInput label="분" value={minutes} onChange={setMinutes} inputMode="numeric" width="100%" />
          <TextInput label="초" value={seconds} onChange={setSeconds} inputMode="numeric" width="100%" />
        </div>
        <div className="button-row">
          <Button label="시간 설정" type="submit" isDisabled={!durationValid} isLoading={pending.has('set_timer')} />
          <Button label="시작 / 재개" variant="primary" isDisabled={timer.state !== 'PAUSED'}
            isLoading={pending.has('start_timer')} onClick={() => run('start_timer')} />
          <Button label="일시정지" isDisabled={timer.state !== 'RUNNING'}
            isLoading={pending.has('pause_timer')} onClick={() => run('pause_timer')} />
          <Button label="초기화" variant="ghost" isLoading={pending.has('reset_timer')} onClick={() => run('reset_timer')} />
        </div>
      </form>
      <Divider />
      <div className="slide-line">
        <strong>슬라이드 제어</strong>
        <Badge label={hasPdf ? `${current_page} / ${page_count}쪽` : 'PDF 미연결'} variant="neutral" />
      </div>
      <div className="button-row">
        <Button label="이전" icon={<Icon icon="chevronLeft" />} isDisabled={!hasPdf}
          isLoading={pending.has('previous_slide')} onClick={() => run('previous_slide')} />
        <Button label="다음" endContent={<Icon icon="chevronRight" />} isDisabled={!hasPdf}
          isLoading={pending.has('next_slide')} onClick={() => run('next_slide')} />
        {([['fullscreen', '전체화면'], ['zoom_in', '확대'], ['zoom_out', '축소']] as const).map(([name, label]) =>
          <Button key={name} label={label} isDisabled={!hasPdf}
            isLoading={pending.has(name)} onClick={() => run(name)} />)}
      </div>
      <form className="page-form" onSubmit={(event) => {
        event.preventDefault();
        if (validPage && hasPdf) run('go_to_page', Number(page));
      }}>
        <TextInput label="이동할 쪽" value={page} onChange={setPage} inputMode="numeric" width="100%"
          placeholder={hasPdf ? `1~${page_count}` : undefined} isDisabled={!hasPdf} />
        <Button label="쪽 이동" type="submit" isDisabled={!validPage || !hasPdf} isLoading={pending.has('go_to_page')} />
      </form>
    </Section>
  );
}
