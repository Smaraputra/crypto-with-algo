import React from 'react';
import { Panel } from '@/components/kit/Panel';
import { EvidenceChip } from '@/components/kit/EvidenceChip';
import type { PublicRejectedRule } from '@/lib/signals/lab/public-record';
import { cn } from '@/lib/utils';

export interface RejectedRuleProps {
  /** The rule's paper result, null while there is none to show. */
  record: PublicRejectedRule | null;
  className?: string;
}

function formatResult(percent: number): string {
  return `${percent > 0 ? '+' : ''}${percent}%`;
}

export const RejectedRule: React.FC<RejectedRuleProps> = ({ record, className }) => {
  const figures = record
    ? [
        { label: 'Taker result', value: record.takerPercent },
        { label: 'Maker result', value: record.makerPercent },
      ]
    : [];

  return (
    <Panel
      as="section"
      aria-labelledby="group-heading-rejected"
      data-testid="rejected-rule"
      className={cn(className)}
    >
      <div className="mb-2">
        <h2 id="group-heading-rejected" className="m-0 text-base font-normal">
          <EvidenceChip kind="rejected" />
        </h2>
      </div>

      <div className="pt-1">
        <h3 className="font-semibold text-foreground text-[15px]">
          Relative value, 8 hours
        </h3>

        <p className="text-[14px] text-muted-foreground mt-1 leading-relaxed">
          Failed its re-validation on 15 October 2026. Its paper record keeps running as a public record.
        </p>

        {figures.length > 0 && (
          <div className="flex flex-wrap gap-4 mt-3 pt-3 border-t border-line text-[14px]">
            {figures.map(({ label, value }) => (
              <div key={label}>
                <span className="block text-[12px] text-muted-foreground">{label}</span>
                <span className="font-semibold text-foreground font-sans tabular-nums">
                  {formatResult(value)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </Panel>
  );
};
