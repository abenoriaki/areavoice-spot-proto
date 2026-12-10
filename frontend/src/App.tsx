import React, { useState } from "react";
import { QaWorkbench } from "./components/QaWorkbench";
import { RespondentApp } from "./components/RespondentApp";

export const App: React.FC = () => {
  const params = new URLSearchParams(window.location.search);
  const initialMode =
    params.get("mode") === "qa" || window.location.pathname.startsWith("/qa")
      ? "qa"
      : "respondent";
  const initialSlug = params.get("c") || "kamata-spot-v1";
  const initialTester = params.get("tester") || "";
  // 社員テストモード: ?sim=1 で開いた端末では記憶し、再読み込み・ブックマーク・?sim=1 の付け忘れでも維持する（?sim=0 で解除）
  const SIM_STORAGE_KEY = "areavoice_spot_employee_sim";
  let rememberedSim = false;
  try {
    if (params.get("sim") === "1") window.localStorage.setItem(SIM_STORAGE_KEY, "1");
    if (params.get("sim") === "0") window.localStorage.removeItem(SIM_STORAGE_KEY);
    rememberedSim = window.localStorage.getItem(SIM_STORAGE_KEY) === "1";
  } catch {
    rememberedSim = false;
  }
  // 本番（VITE_HIDE_TEST_TOOLS=1 でビルド）では社員テストを使わない（サーバー側でも受け付けない）
  const hideTestTools = import.meta.env.VITE_HIDE_TEST_TOOLS === "1";
  const isSimUrl =
    !hideTestTools &&
    (params.get("sim") === "1" || Boolean(initialTester) || (params.get("sim") !== "0" && rememberedSim));

  const [mode, setMode] = useState<"respondent" | "qa">(initialMode);
  const [campaignSlug, setCampaignSlug] = useState<string>(initialSlug);
  const [employeeSim, setEmployeeSim] = useState<boolean>(isSimUrl);

  if (mode === "respondent") {
    return (
      <RespondentApp
        key={`${campaignSlug}-${employeeSim ? "sim" : "live"}`}
        initialCampaignSlug={campaignSlug}
        forceEmployeeSim={employeeSim}
        initialTesterName={initialTester}
        onToggleSimMode={(enabled) => setEmployeeSim(enabled)}
        onOpenQa={() => setMode("qa")}
      />
    );
  }

  return (
    <div>
      <header className="top-bar">
        <div className="brand">
          <span className="brand-dot" />
          <span>Area Voice</span>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <button
            type="button"
            className="btn btn-outline btn-sm"
            onClick={() => setMode("respondent")}
          >
            インタビュー画面へ戻る
          </button>
        </div>
      </header>

      <QaWorkbench
        onLaunchLiveSim={(slug) => {
          setCampaignSlug(slug);
          setEmployeeSim(true);
          setMode("respondent");
        }}
      />
    </div>
  );
};
