import type { Worksheet } from '../api';

export type Range = {
  startRow: number;
  endRow: number;
  startColumn: number;
  endColumn: number;
};

export type Snapshot = { rows: string[][]; layout: Worksheet['layout'] };

export type Editor = {
  snapshot(): Snapshot;
  selection(): Range | undefined;
  setEditable(value: boolean): void;
  finishEditing(): Promise<void>;
  mergeTitle(merge: boolean): void;
  dispose(): void;
};

export function mountWorksheet(
  container: HTMLElement | undefined,
  values: string[][],
  layout: Worksheet['layout'],
  editable: boolean,
  hooks: {
    onChange: () => void;
    onError: (message: string) => void;
    canEdit: (row: number, column: number) => boolean;
    onSelect?: (range?: Range) => void;
    fixedColumns?: number;
  },
): Editor;
