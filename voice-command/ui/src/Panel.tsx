import type { ReactNode } from 'react';
import { Card } from '@astryxdesign/core/Card';
import type { DashboardState, Perform } from './api';

export type PanelProps = { state: DashboardState; perform: Perform; pending: Set<string> };

/** Astryx Card 위에 제목 줄과 본문을 헤어라인으로 나눈 공통 패널. */
export function Panel({ title, meta, action, className, children }: {
  title: string; meta?: ReactNode; action?: ReactNode; className?: string; children: ReactNode;
}) {
  return (
    <Card padding={0} className={`panel${className ? ` ${className}` : ''}`}>
      <header className="panel-head">
        <div className="panel-title">
          <h2>{title}</h2>
          {meta}
        </div>
        {action}
      </header>
      <div className="panel-body">{children}</div>
    </Card>
  );
}

/** 패널 안에서 하위 묶음을 구분하는 작은 제목. */
export function Subhead({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="subhead">
      <h3>{title}</h3>
      {children}
    </div>
  );
}
