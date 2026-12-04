import { useState } from 'react';
import { Badge } from '@astryxdesign/core/Badge';
import { Button } from '@astryxdesign/core/Button';
import { ButtonGroup } from '@astryxdesign/core/ButtonGroup';
import { Code } from '@astryxdesign/core/Code';
import { Divider } from '@astryxdesign/core/Divider';
import { EmptyState } from '@astryxdesign/core/EmptyState';
import { Icon } from '@astryxdesign/core/Icon';
import { NumberInput } from '@astryxdesign/core/NumberInput';
import { ProgressBar } from '@astryxdesign/core/ProgressBar';
import { StatusDot } from '@astryxdesign/core/StatusDot';
import type { StatusDotVariant } from '@astryxdesign/core/StatusDot';
import { Text } from '@astryxdesign/core/Text';
import { TextInput } from '@astryxdesign/core/TextInput';
import type { DashboardState, Perform, RemoteEvent, ToolSpec } from './api';
import { clock, inputText, logNames, logText, micDetail, mmss, selectedTool, sources, sttDetail } from './format';
import { Panel, Subhead } from './Panel';
import type { PanelProps } from './Panel';

const timerStates = { IDLE: '대기', PAUSED: '준비 · 일시정지', RUNNING: '진행 중', FINISHED: '시간 종료' } as const;
const timerBadges = { IDLE: 'neutral', PAUSED: 'neutral', RUNNING: 'success', FINISHED: 'error' } as const;
const ledModes: Record<string, string> = {
  MANUAL: '대기', ARMED: '마감 예약', WARN: '1분 경고 점멸', FINISH: '종료 점멸', DONE: '종료 점멸 완료',
};

function basename(path: string) {
  return path.split(/[\\/]/).filter(Boolean).at(-1) ?? path;
}

export function TimerPanel({ state, pending, perform }: PanelProps) {
  const [minutes, setMinutes] = useState(2);
  const [seconds, setSeconds] = useState(0);
  const [page, setPage] = useState<number | null>(null);
  const { timer, current_page, page_count, timer_led, timer_led_pin } = state;
  const total = minutes * 60 + seconds;
  const durationValid = seconds < 60 && total >= 1 && total <= 7200;
  const hasPdf = current_page != null;
  const validPage = page != null && page >= 1 && page <= page_count;
  const pdfPath = state.pdf ?? state.pdf_path;
  const ledOn = Boolean(timer_led?.level);
  const ledText = timer_led_pin > 0
    ? `GPIO${timer_led_pin} 타이머 LED · ${timer_led ? ledModes[timer_led.mode_name] ?? timer_led.mode_name
      : state.running ? '사용 불가' : '리모컨 대기'}`
    : '타이머 LED 꺼짐';
  const remaining = timer.remaining_seconds;
  const progressVariant = timer.state === 'FINISHED' ? 'error'
    : timer.state === 'RUNNING' && remaining <= 60 ? 'warning' : 'accent';

  function run(tool_name: string, value?: number) {
    void perform(tool_name, '/api/tool/run', { tool_name, value });
  }

  return (
    <Panel title="발표 타이머" className="timer-panel"
      meta={<Badge label={timerStates[timer.state]} variant={timerBadges[timer.state]} />}>
      <div className="clock">
        <output className="countdown" data-state={timer.state} aria-label="남은 시간">{mmss(remaining)}</output>
        <ProgressBar label="남은 시간 비율" isLabelHidden value={remaining}
          max={Math.max(timer.duration_seconds, 1)} variant={progressVariant} />
        <div className="clock-meta">
          <span className="led">
            <StatusDot variant={ledOn ? (timer.state === 'FINISHED' ? 'error' : 'warning') : 'neutral'}
              label={ledOn ? '타이머 LED 켜짐' : '타이머 LED 꺼짐'}
              isPulsing={ledOn && timer.state === 'RUNNING'} />
            <Text type="supporting" color="secondary">{ledText}</Text>
          </span>
          <Text type="supporting" color="secondary" hasTabularNumbers>
            설정 {mmss(timer.duration_seconds)}
          </Text>
        </div>
      </div>

      <form className="row row-end" onSubmit={(event) => {
        event.preventDefault();
        if (durationValid) run('set_timer', total);
      }}>
        <NumberInput label="분" value={minutes} onChange={setMinutes} min={0} max={120}
          isIntegerOnly width="100%" />
        <NumberInput label="초" value={seconds} onChange={setSeconds} min={0} max={59}
          isIntegerOnly width="100%" />
        <Button label="시간 설정" type="submit" isDisabled={!durationValid} isLoading={pending.has('set_timer')} />
      </form>
      <div className="controls">
        <Button label="시작 · 재개" variant="primary" width="100%" isDisabled={timer.state !== 'PAUSED'}
          isLoading={pending.has('start_timer')} onClick={() => run('start_timer')} />
        <Button label="일시정지" width="100%" isDisabled={timer.state !== 'RUNNING'}
          isLoading={pending.has('pause_timer')} onClick={() => run('pause_timer')} />
        <Button label="초기화" variant="ghost" isLoading={pending.has('reset_timer')} onClick={() => run('reset_timer')} />
      </div>

      <Divider />

      <Subhead title="슬라이드">
        <Badge label={hasPdf ? `${current_page} / ${page_count}쪽` : 'PDF 미연결'} variant="neutral" />
      </Subhead>
      <div className="row">
        <ButtonGroup label="쪽 넘기기" isDisabled={!hasPdf}>
          <Button label="이전" icon={<Icon icon="chevronLeft" />} isLoading={pending.has('previous_slide')}
            onClick={() => run('previous_slide')} />
          <Button label="다음" endContent={<Icon icon="chevronRight" />} isLoading={pending.has('next_slide')}
            onClick={() => run('next_slide')} />
        </ButtonGroup>
        <ButtonGroup label="화면 보기" isDisabled={!hasPdf}>
          {([['fullscreen', '전체화면'], ['zoom_in', '확대'], ['zoom_out', '축소']] as const).map(([name, label]) =>
            <Button key={name} label={label} isLoading={pending.has(name)} onClick={() => run(name)} />)}
        </ButtonGroup>
      </div>
      <form className="row row-end" onSubmit={(event) => {
        event.preventDefault();
        if (validPage && hasPdf && page != null) run('go_to_page', page);
      }}>
        <NumberInput label="이동할 쪽" value={page} onChange={setPage} min={1} max={Math.max(page_count, 1)}
          isIntegerOnly width="100%" isDisabled={!hasPdf}
          placeholder={hasPdf ? `1~${page_count}` : undefined} />
        <Button label="쪽 이동" type="submit" isDisabled={!validPage || !hasPdf} isLoading={pending.has('go_to_page')} />
      </form>
      <div className="pdf-line">
        <div className="pdf-name">
          <Text type="supporting" color="secondary">MuPDF</Text>
          {pdfPath ? <Code>{basename(pdfPath)}</Code> : <Text type="supporting" color="secondary">PDF 경로 미설정</Text>}
        </div>
        <div className="row row-tight">
          <Button label="열기" size="sm" icon={<Icon icon="externalLink" />} isDisabled={!state.pdf_path}
            isLoading={pending.has('pdf')}
            onClick={() => void perform('pdf', '/api/pdf/open', { pdf_path: state.pdf_path },
              'MuPDF 창을 연결했습니다.')} />
          <Button label="포커스" size="sm" variant="ghost" isDisabled={!state.window_id}
            isLoading={pending.has('focus')} onClick={() => void perform('focus', '/api/pdf/focus')} />
        </div>
      </div>
    </Panel>
  );
}

type Tone = { variant: StatusDotVariant; label: string; pulsing?: boolean };
const idle: Tone = { variant: 'neutral', label: '대기' };

function Stage({ name, tech, tone, value, detail }: {
  name: string; tech: string; tone: Tone; value?: string; detail?: string;
}) {
  return (
    <li className="stage">
      <div className="stage-head">
        <span className="stage-name">{name}</span>
        <span className="stage-tone">
          <StatusDot variant={tone.variant} label={`${name} ${tone.label}`} isPulsing={tone.pulsing} />
          <Text type="supporting" color="secondary">{tone.label}</Text>
        </span>
      </div>
      <Text type="supporting" color="secondary">{tech}</Text>
      <div className="stage-value">
        {value ? <Text weight="semibold" maxLines={2} wordBreak="break-word">{value}</Text>
          : <Text color="secondary">—</Text>}
      </div>
      {detail && <Text type="supporting" color="secondary" hasTabularNumbers wordBreak="break-word">{detail}</Text>}
    </li>
  );
}

export function PipelinePanel({ state, tools, connected, pending, perform }: {
  state: DashboardState; tools: ToolSpec[]; connected: boolean; pending: boolean; perform: Perform;
}) {
  const [text, setText] = useState('');
  const { last_input: input, mic_stats: mic, last_stt: stt, last_decision: decision, last_tool: tool } = state;
  const kind = tools.find((spec) => spec.id === tool?.tool_id)?.kind;
  const system2ms = tool?.details?.raw_calls?.[0]?.ms;

  const inputTone: Tone = !input ? idle
    : input.status === 'recording' ? { variant: 'accent', label: '녹음 중', pulsing: true }
    : input.status === 'discarded' ? { variant: 'warning', label: '건너뜀' }
    : { variant: 'success', label: '수신' };
  const sttTone: Tone = !stt ? idle
    : stt.skipped ? { variant: 'warning', label: '건너뜀' }
    : stt.text ? { variant: 'success', label: '인식' } : { variant: 'warning', label: '음성 없음' };
  const decisionTone: Tone = !decision ? idle
    : decision.error ? { variant: 'error', label: '오류' }
    : decision.tool_id ? { variant: 'success', label: '선택' }
    : decision.tool_name === 'none' ? { variant: 'warning', label: '명령 없음' } : idle;
  const toolTone: Tone = !tool ? idle : tool.ok ? { variant: 'success', label: '완료' } : { variant: 'error', label: '실패' };

  return (
    <Panel title="명령 파이프라인" className="pipeline-panel"
      action={<span className="inline-status">
        <StatusDot variant={connected ? 'success' : 'warning'} label={connected ? '실시간 연결' : '연결 중'}
          isPulsing={!connected} />
        <Text type="supporting" color="secondary">{connected ? 'SSE 실시간 연결' : '서버 연결 중'}</Text>
      </span>}>
      <ol className="trace" aria-label="명령 처리 흐름">
        <Stage name="Input" tech="GPIO 버튼 · USB 20ms AC" tone={inputTone}
          value={input ? [sources[input.source] ?? input.source, inputText(input) || '녹음 완료'].join(' · ') : undefined}
          detail={mic ? micDetail(mic) : undefined} />
        <Stage name="VAD · STT" tech="Silero VAD · Sherpa-ONNX" tone={sttTone}
          value={stt?.text || stt?.skipped}
          detail={stt ? sttDetail(stt) || undefined : undefined} />
        <Stage name="System 1 Decision" tech="Gemini 도구 선택" tone={decisionTone}
          value={decision?.error || selectedTool(decision?.tool_id, decision?.tool_name) || undefined}
          detail={decision?.latency_ms != null
            ? `${decision.latency_ms}ms${decision.param_value != null ? ` · 입력값 ${decision.param_value}` : ''}`
            : undefined} />
        <Stage name="Tool · System 2" tech="Code 도구 · System 2" tone={toolTone}
          value={tool?.message}
          detail={tool ? [selectedTool(tool.tool_id, tool.tool_name),
            kind === 'system2' ? `System 2${system2ms == null ? '' : ` ${system2ms}ms`}` : kind === 'code' ? 'Code' : '',
            tool.after_release_ms == null ? '' : `버튼 뗀 뒤 ${tool.after_release_ms}ms`]
            .filter(Boolean).join(' · ') : undefined} />
      </ol>
      <Divider />
      <form className="row row-end" onSubmit={(event) => {
        event.preventDefault();
        if (text.trim()) void perform('text', '/api/command/text', { text: text.trim() });
      }}>
        <TextInput label="텍스트 명령 테스트" value={text} onChange={setText} width="100%"
          placeholder="예: 2분 타이머 맞추고 시작해" hasClear />
        <Button label="명령 실행" type="submit" variant="primary" isLoading={pending} isDisabled={!text.trim()} />
      </form>
    </Panel>
  );
}

export function EventLogPanel({ logs }: { logs: RemoteEvent[] }) {
  const entries = logs.filter((event) => event.type in logNames)
    .sort((left, right) => right.timestamp - left.timestamp);
  return (
    <Panel title="이벤트 로그" className="log-panel"
      meta={<Text type="supporting" color="secondary" hasTabularNumbers>최근 {entries.length}건</Text>}>
      <div className="log-frame">
        {entries.length ? (
          <ol className="log" aria-label="최근 이벤트" tabIndex={0}>
            {entries.map((event, index) => <li key={`${event.timestamp}-${index}`} data-type={event.type}>
              <time dateTime={new Date(event.timestamp * 1000).toISOString()}>{clock.format(event.timestamp * 1000)}</time>
              <span className="log-kind">{event.type === 'warning'
                ? <Badge label={logNames[event.type]} variant="warning" /> : logNames[event.type]}</span>
              <span className="log-text">{logText(event)}</span>
            </li>)}
          </ol>
        ) : (
          <div className="log-empty">
            <EmptyState isCompact title="아직 이벤트가 없습니다"
              description="버튼을 누르거나 텍스트 명령을 실행하면 처리 과정이 순서대로 기록됩니다." />
          </div>
        )}
      </div>
    </Panel>
  );
}
