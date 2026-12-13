// 班級總覽頁：名冊上有、但這一期還沒有任何相本收錄的孩子
// 相本開好之後才入學的孩子不會自己出現在相本裡，這裡提示老師並讓他自己補進來。
// 加入後沒有移除的入口，所以不預先勾選，並提醒先確認孩子這一期有在班上。

import { useState } from "react";
import toast from "react-hot-toast";
import { UserPlus } from "lucide-react";

import { addRosterChildren } from "../api/projectApi";
import { getApiErrorMessage } from "../utils/apiError";
import FormModal from "./FormModal";
import { Button, FormField } from "./ui";

const MAX_LISTED_NAMES = 5;

export default function AddRosterChildrenNotice({ projectId, rosterChildren, onAdded }) {
  const [isOpen, setIsOpen] = useState(false);
  const [selectedIds, setSelectedIds] = useState([]);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const listedNames = rosterChildren.slice(0, MAX_LISTED_NAMES).map(child => child.name).join("、");
  const isEverySelected = selectedIds.length === rosterChildren.length;

  const openModal = () => {
    setSelectedIds([]);
    setIsOpen(true);
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (selectedIds.length === 0) return;
    setIsSubmitting(true);
    try {
      await addRosterChildren(projectId, selectedIds);
      toast.success(`已加入 ${selectedIds.length} 位孩子`);
      setIsOpen(false);
      await onAdded();
    } catch (error) {
      toast.error(getApiErrorMessage(error, "加入失敗"));
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <>
      <section
        aria-label="名冊上還沒加入相本的孩子"
        className="mb-4 flex flex-col gap-3 rounded-lg border border-amber-200 bg-amber-50 p-3 sm:flex-row sm:items-center sm:justify-between"
      >
        <div className="min-w-0 text-sm text-amber-900">
          <p className="font-medium">名冊上有 {rosterChildren.length} 位孩子還沒加入這一期的相本</p>
          <p className="mt-0.5 break-words text-xs leading-5 text-amber-800">
            {listedNames}
            {rosterChildren.length > MAX_LISTED_NAMES && ` 等 ${rosterChildren.length} 位`}
          </p>
        </div>
        <Button size="sm" variant="primary" className="flex-shrink-0" onClick={openModal}>
          <UserPlus className="h-4 w-4" />
          加入相本
        </Button>
      </section>

      <FormModal
        isOpen={isOpen}
        title="從名冊加入孩子"
        onClose={() => { if (!isSubmitting) setIsOpen(false); }}
        maxWidthClass="max-w-lg"
      >
        <form className="space-y-4" onSubmit={handleSubmit}>
          <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-900">
            請只勾這一期有在班上的孩子，加入後不能再從相本移除。其他孩子已經放好的照片和文字不受影響。
          </p>

          <FormField label={`要加入的孩子（已選 ${selectedIds.length}／${rosterChildren.length}）`}>
            <div className="max-h-56 divide-y divide-gray-100 overflow-y-auto rounded-lg border border-gray-200">
              {rosterChildren.map(child => (
                <label
                  key={child.roster_child_id}
                  className="flex min-h-11 items-center gap-2 px-3 py-2 text-sm text-gray-800 hover:bg-gray-50"
                >
                  <input
                    type="checkbox"
                    checked={selectedIds.includes(child.roster_child_id)}
                    onChange={event => setSelectedIds(current => (
                      event.target.checked
                        ? [...current, child.roster_child_id]
                        : current.filter(id => id !== child.roster_child_id)
                    ))}
                  />
                  <span className="min-w-0 flex-1 truncate">{child.name}</span>
                </label>
              ))}
            </div>
          </FormField>

          <div className="flex flex-wrap items-center justify-end gap-2">
            {rosterChildren.length > 1 && (
              <Button
                variant="ghost"
                size="sm"
                className="mr-auto"
                disabled={isSubmitting}
                onClick={() => setSelectedIds(
                  isEverySelected ? [] : rosterChildren.map(child => child.roster_child_id),
                )}
              >
                {isEverySelected ? "全部取消" : "全選"}
              </Button>
            )}
            <Button onClick={() => setIsOpen(false)} disabled={isSubmitting}>取消</Button>
            <Button type="submit" variant="success" disabled={isSubmitting || selectedIds.length === 0}>
              <UserPlus className="h-4 w-4" />
              {isSubmitting ? "加入中..." : "確認加入"}
            </Button>
          </div>
        </form>
      </FormModal>
    </>
  );
}
