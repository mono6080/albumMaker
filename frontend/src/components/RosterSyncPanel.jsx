// 園所管理頁：每日名冊同步的最近一次結果
// 新生由排程自動加入；離園、換班、老師異動只列在這裡，由管理員用本頁既有功能處理。

import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";

import { fetchRosterSyncStatus } from "../api/organizationApi";
import { getApiErrorMessage } from "../utils/apiError";
import { Badge, Surface } from "./ui";

const formatDateTime = (value) => new Date(value).toLocaleString("zh-TW", {
  month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
});

function getStatusBadge(status) {
  if (!status.ran_at) return { tone: "neutral", label: "尚未執行過" };
  if (status.error) return { tone: "danger", label: "上次執行失敗" };
  if (status.is_stale) return { tone: "warning", label: "超過一天沒有更新" };
  return { tone: "success", label: "正常" };
}

export default function RosterSyncPanel() {
  const [status, setStatus] = useState(null);
  const [loadError, setLoadError] = useState("");

  useEffect(() => {
    let isCurrent = true;
    fetchRosterSyncStatus()
      .then(response => { if (isCurrent) setStatus(response.data); })
      .catch(error => {
        if (isCurrent) setLoadError(getApiErrorMessage(error, "讀取同步結果失敗"));
      });
    return () => { isCurrent = false; };
  }, []);

  if (!status && !loadError) return null;
  const badge = status && getStatusBadge(status);

  return (
    <Surface as="section" aria-label="行政系統名冊同步" className="mb-5">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-gray-800">
          <RefreshCw className="h-4 w-4 text-indigo-600" />
          行政系統名冊同步
        </h2>
        {badge && <Badge tone={badge.tone}>{badge.label}</Badge>}
        {status?.ran_at && (
          <span className="text-xs text-gray-500">上次執行 {formatDateTime(status.ran_at)}</span>
        )}
      </div>
      <p className="mt-1 text-xs leading-5 text-gray-500">
        每天凌晨自動把新生加進名冊。離園、換班和老師異動不會自動改，只列在這裡，要請你手動處理。
      </p>
      {loadError && <p role="alert" className="mt-2 text-xs text-red-700">{loadError}</p>}
      {status?.error && (
        <p role="alert" className="mt-2 break-words rounded-lg bg-red-50 px-3 py-2 text-xs leading-5 text-red-700">
          {status.error}
        </p>
      )}
      {status?.ran_at && (
        <div className="mt-3 grid gap-3 lg:grid-cols-2">
          <div className="min-w-0 rounded-lg border border-gray-200 p-3">
            <h3 className="text-xs font-semibold text-gray-700">待處理（{status.pending.length}）</h3>
            {status.pending.length === 0 ? (
              <p className="mt-2 text-xs text-gray-500">名冊與行政系統一致。</p>
            ) : (
              <ul className="mt-2 max-h-48 space-y-1.5 overflow-y-auto text-xs leading-5 text-gray-700">
                {status.pending.map(row => (
                  <li key={`${row.kind}:${row.detail}`} className="break-words">
                    <span className="font-medium text-amber-700">{row.kind}</span> {row.detail}
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="min-w-0 rounded-lg border border-gray-200 p-3">
            <h3 className="text-xs font-semibold text-gray-700">
              近 30 天自動加入（{status.recent_joined.length}）
            </h3>
            {status.recent_joined.length === 0 ? (
              <p className="mt-2 text-xs text-gray-500">沒有新加入的孩子。</p>
            ) : (
              <ul className="mt-2 max-h-48 space-y-1.5 overflow-y-auto text-xs leading-5 text-gray-700">
                {status.recent_joined.map(row => (
                  <li key={`${row.joined_at}:${row.detail}`} className="break-words">
                    <span className="text-gray-500">{formatDateTime(row.joined_at)}</span> {row.detail}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </Surface>
  );
}
