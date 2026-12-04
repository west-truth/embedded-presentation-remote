import { useEffect, useMemo, useState } from 'react';
import { Badge } from '@astryxdesign/core/Badge';
import { Button } from '@astryxdesign/core/Button';
import { Code } from '@astryxdesign/core/Code';
import { Collapsible } from '@astryxdesign/core/Collapsible';
import { Divider } from '@astryxdesign/core/Divider';
import { EmptyState } from '@astryxdesign/core/EmptyState';
import { Icon } from '@astryxdesign/core/Icon';
import { NumberInput } from '@astryxdesign/core/NumberInput';
import { Table } from '@astryxdesign/core/Table';
import type { TableColumn } from '@astryxdesign/core/Table';
import { Text } from '@astryxdesign/core/Text';
import { TextInput } from '@astryxdesign/core/TextInput';
import type { ToolSpec } from './api';
import { Panel, Subhead } from './Panel';
import type { PanelProps } from './Panel';

export function SettingsPanel({ state, pending, perform }: PanelProps) {
  const { pdf_path, alsa_device, timer_led_pin, model_dir, stt_threads } = state;
  const [key, setKey] = useState('');
  const [pdf, setPdf] = useState(pdf_path ?? '');
  const [alsa, setAlsa] = useState(alsa_device);
  const [pin, setPin] = useState(timer_led_pin);
  const [model, setModel] = useState(model_dir ?? '');
  const [threads, setThreads] = useState(stt_threads);
  const hardwareBusy = state.running || state.calibration.status === 'running';

  useEffect(() => {
    setPdf(pdf_path ?? '');
    setAlsa(alsa_device);
    setPin(timer_led_pin);
    setModel(model_dir ?? '');
    setThreads(stt_threads);
  }, [pdf_path, alsa_device, timer_led_pin, model_dir, stt_threads]);

  async function saveKey(clear: boolean) {
    const saved = await perform('key', '/api/config', clear ? { clear_api_key: true } : { gemini_api_key: key.trim() },
      clear ? '저장된 Gemini 키를 삭제했습니다.' : 'Gemini 키를 저장했습니다.');
    if (saved) setKey('');
  }

  return (
    <Panel title="환경 설정" className="settings-panel">
      <form className="stack" onSubmit={(event) => {
        event.preventDefault();
        if (key.trim()) void saveKey(false);
      }}>
        <Subhead title="Gemini API">
          <Badge label={state.api_key_configured ? '저장됨' : '미설정'}
            variant={state.api_key_configured ? 'success' : 'warning'} />
        </Subhead>
        <TextInput type="password" label="API 키" value={key} onChange={setKey} width="100%" autoComplete="off"
          placeholder={state.api_key_masked ?? '새 API 키 입력'}
          description="System 1 Decision과 System 2 호출에 사용합니다." />
        <div className="row">
          <Button label="키 저장" type="submit" isDisabled={!key.trim()} isLoading={pending.has('key')} />
          <Button label="저장된 키 삭제" variant="ghost"
            isDisabled={!state.api_key_configured || pending.has('key')} onClick={() => void saveKey(true)} />
        </div>
      </form>

      <Divider />

      <form className="stack" onSubmit={(event) => {
        event.preventDefault();
        const updated = hardwareBusy ? { pdf_path: pdf.trim() } : {
          pdf_path: pdf.trim(), alsa_device: alsa, timer_led_pin: pin,
          model_dir: model.trim(), stt_threads: threads,
        };
        void perform('config', '/api/config', updated, '환경 설정을 저장했습니다.');
      }}>
        <Subhead title="발표 자료" />
        <TextInput label="발표 PDF 경로" value={pdf} onChange={setPdf} width="100%"
          placeholder="/home/pi/Documents/presentation.pdf" />
        <div className="row">
          <Button label="MuPDF 열기 · 연결" icon={<Icon icon="externalLink" />}
            isLoading={pending.has('pdf')} isDisabled={!pdf.trim()}
            onClick={() => void perform('pdf', '/api/pdf/open', { pdf_path: pdf.trim() }, 'MuPDF 창을 연결했습니다.')} />
          <Button label="창 포커스" variant="ghost" isDisabled={!state.window_id}
            isLoading={pending.has('focus')} onClick={() => void perform('focus', '/api/pdf/focus')} />
        </div>

        <Subhead title="장치" />
        <div className="fields">
          <TextInput label="ALSA 장치" value={alsa} onChange={setAlsa} width="100%" isDisabled={hardwareBusy} />
          <NumberInput label="타이머 LED 핀 (0=끔)" value={pin} onChange={setPin} min={0} max={27} isIntegerOnly
            width="100%" isDisabled={hardwareBusy} />
        </div>
        <div className="collapsible">
          <Collapsible defaultIsOpen={false} trigger={<Text weight="medium">STT 모델 설정</Text>}>
            <div className="fields collapsible-body">
              <TextInput label="모델 경로" value={model} onChange={setModel} width="100%"
                placeholder="기본 경로 자동 탐색" isDisabled={hardwareBusy} />
              <NumberInput label="스레드 수" value={threads} onChange={setThreads} min={1} max={8} isIntegerOnly
                width="100%" isDisabled={hardwareBusy} />
            </div>
          </Collapsible>
        </div>
        {hardwareBusy && <Text type="supporting" color="secondary" display="block">
          장치와 STT 설정은 리모컨과 마이크 보정이 끝난 뒤 변경할 수 있습니다.
        </Text>}
        <div className="row">
          <Button label="환경 설정 저장" type="submit" variant="primary" isLoading={pending.has('config')} />
        </div>
      </form>
    </Panel>
  );
}

type ToolRow = { id: number; name: string; description: string; kind: ToolSpec['kind'] };

const toolColumns: TableColumn<ToolRow>[] = [
  { key: 'id', header: '#', width: { type: 'pixel', value: 52 },
    renderCell: (tool) => <Text color="secondary" hasTabularNumbers>#{tool.id}</Text> },
  { key: 'name', header: '도구', width: { type: 'proportional', value: 1, minWidth: 150 },
    renderCell: (tool) => <Code>{tool.name}</Code> },
  { key: 'description', header: '설명', width: { type: 'proportional', value: 2.2, minWidth: 200 },
    renderCell: (tool) => <Text color="secondary">{tool.description}</Text> },
  { key: 'kind', header: '실행', width: { type: 'pixel', value: 96 },
    renderCell: (tool) => tool.kind === 'system2'
      ? <Badge label="System 2" variant="neutral" /> : <Text color="secondary">Code</Text> },
];

export function ToolsPanel({ tools }: { tools: ToolSpec[] }) {
  const rows = useMemo<ToolRow[]>(() => tools.map(({ id, name, description, kind }) =>
    ({ id, name, description, kind })), [tools]);
  const system2 = tools.filter((tool) => tool.kind === 'system2').length;
  return (
    <Panel title="등록된 도구" className="tools-panel"
      meta={<Text type="supporting" color="secondary" hasTabularNumbers>
        {tools.length}개 · Code {tools.length - system2} · System 2 {system2}
      </Text>}>
      <Table data={rows} columns={toolColumns} idKey="id" density="compact" verticalAlign="top"
        emptyState={<EmptyState isCompact title="도구 목록을 불러오는 중입니다" />} />
    </Panel>
  );
}
