// Build both one-page guides from the same version as the Windows installer.
// Run with node tools/quickstart.cjs using playwright-core and Chrome.
const { chromium } = require("playwright-core");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "..");
const [,version,rc] = readFileSync(path.join(root,"runtime_paths.py"),"utf8")
  .match(/^VERSION = "(\d+\.\d+\.\d+-rc\.(\d+))"$/m);
const app = "PocketDock-v" + version + ".zip";
const catalog = "PocketDock-Library-v4.zip";
const guides = {
  KO: {
    title:"Windows 빠른 시작", needs:"Windows 11 x64 · 여유 공간 6 GB · 첫 설치 시 인터넷 연결",
    steps:[
      ["설치 파일 받기", "연구팀에서 받은 <b>"+app+"</b>의 압축을 푸세요. 화합물 목록 v4가 들어 있습니다. 목록이 보이지 않을 때만 <b>"+catalog+"</b>을 받아 라이브러리에서 여세요."],
      ["설치하고 다시 열기", "기존 앱에서 계산이 끝나거나 중단된 것을 확인하고 검은 서버 창을 닫으세요. <b>PocketDock-Setup.exe</b>를 열고 Y와 Enter를 누르세요. 새 서버 창은 열어 두세요. 다음부터는 바탕화면의 <b>PocketDock RC</b>를 두 번 클릭하세요. 브라우저만 닫았다면 <a href='http://127.0.0.1:8078/'>127.0.0.1:8078</a>을 여세요."],
      ["첫 실행 확인하기", "복원한 작업이 있으면 <b>대기열 열기 → 전체 재개</b>를 누르세요. 새로 시작한다면 워크벤치에서 <b>BRD4 · O60885 → 카페인 예시 입력 → 자동 비교 실행</b>을 차례로 눌러 보세요."],
      ["단백질 이름과 번호 맞추기", "오스테오폰틴은 SPP1 · P10451입니다. SGPP1 · Q9BX95는 다른 단백질입니다. 포켓 사전 검사에서 통과한 후보가 없으면 자동 도킹은 시작되지 않습니다. <b>포켓 목록 보기</b>에서 이유를 확인하세요."],
      ["여러 화합물 비교하기", "<b>라이브러리 → 패널 설정</b>에서 표적과 화합물을 고르세요. 공통 포켓을 고르는 동안 기다리세요. <b>패널 도킹 실행</b> 옆에서 실제 계산할 수를 확인하세요. 대기열에서 순서를 바꾸거나 대기 중인 작업을 취소할 수 있습니다."],
      ["자리를 비우기 전에", "CPU 기본값은 50%입니다. 환경설정에서 라이브러리 도킹을 자동 또는 순차 실행으로 바꿀 수 있습니다. 일반 모드에서 마지막 탭을 닫으면 30초 뒤 중단을 요청합니다. 계속하려면 환경설정에서 연속 실행이나 야간 실행을 선택하고 PC와 서버 창을 켜 두세요."],
      ["결과 읽기", "<b>연구노트 → 실행 기록 → 결과 보기</b>에서 Excel과 3D 보고서 ZIP을 받으세요. 압축을 풀면 HTML은 오프라인에서도 열립니다. 표와 3D 화면의 포켓 ID를 확인하세요. 같은 구조와 포켓 안에서 점수를 비교하고 실제 결합은 실험으로 확인하세요."]
    ],
    footer:"연구팀 시험판 · Windows 실기 검증이 남아 있습니다. 전자서명이 없어 설치가 차단되면 기관 전산 담당자에게 문의하세요."
  },
  EN: {
    title:"Windows quick start", needs:"Windows 11 x64 · 6 GB free · Internet access for first installation",
    steps:[
      ["Download the installer", "Extract <b>"+app+"</b> from the research team. It includes the v4 library. Only if the library is missing, download <b>"+catalog+"</b> and open it in Library."],
      ["Install and reopen", "Let any previous run finish or pause, then close its server window. Run <b>PocketDock-Setup.exe</b>, press Y and Enter. Keep the new server window open. Next time, double-click <b>PocketDock RC</b> on the desktop. If only the browser closed, open <a href='http://127.0.0.1:8078/'>127.0.0.1:8078</a>."],
      ["Check your first run", "To resume restored work, choose <b>대기열 열기 → 전체 재개</b>. For a new example in Workbench (워크벤치), choose <b>BRD4 · O60885 → 카페인 예시 입력 → 자동 비교 실행</b>."],
      ["Confirm the target", "Check the UniProt ID. Osteopontin is SPP1 · P10451. SGPP1 · Q9BX95 is a different protein. If no site passes preflight, automatic docking stops. Open <b>포켓 목록 보기</b> to see why."],
      ["Compare compounds", "In Library (라이브러리), choose a panel and target. Wait for pocket selection. Check the sample size beside <b>패널 도킹 실행</b> before starting. Use <b>대기열 열기</b> to reorder or cancel waiting runs."],
      ["Before leaving", "CPU defaults to 50%. Choose automatic or serial panels in Settings. Normal mode requests a pause 30 seconds after the last tab closes. For continuous or overnight use, select the mode in <b>환경설정</b>. Keep the PC and server running."],
      ["Read results", "Open <b>연구노트 → 실행 기록 → 결과 보기</b>. Extract the Excel and 3D report ZIP. The HTML opens offline. Match pocket IDs in the viewer and workbook. Compare scores within one structure and pocket. Confirm binding experimentally."]
    ],
    footer:"Unsigned research preview · Windows hardware validation is pending. If installation is blocked, contact your IT team."
  }
};
(async () => {
  const browser = await chromium.launch({channel:"chrome"});
  try {
    for (const [lang,g] of Object.entries(guides)) {
      const page = await browser.newPage();
      await page.setContent(`<!doctype html><html lang="${lang.toLowerCase()}"><meta charset="utf-8">
        <title>PocketDock · ${g.title}</title><style>
        @page { size:A4; margin:0 }
        * { box-sizing:border-box }
        body { margin:0; color:#203938; font:14px/1.55 "Arial","Apple SD Gothic Neo","Malgun Gothic",sans-serif; word-break:keep-all }
        main { width:210mm; padding:13mm 16mm; min-height:295mm; display:flex; flex-direction:column; justify-content:space-between; gap:14px }
        header { color:white; background:#10473f; border-radius:16px; padding:22px 28px }
        h1 { margin:6px 0; font-size:32px; line-height:1.25 }
        h2 { margin:0 0 3px; font-size:18px }
        section { display:grid; grid-template-columns:32px 1fr; gap:12px }
        span { background:#e4f3ee; text-align:center; color:#075946; border-radius:9px; line-height:32px; height:32px; font-weight:bold }
        b,a { color:#05695e }
        footer { border-top:1px solid #cadeda; padding-top:12px; color:#4b6460; font-size:12.5px }
        </style><main><header>PocketDock &nbsp; / &nbsp; RC${rc}<h1>${g.title}</h1>${g.needs}</header>
        ${g.steps.map(([title,body],i)=>`<section><span>${i+1}</span><div><h2>${title}</h2>${body}</div></section>`).join("")}
        <footer>${g.footer}</footer></main></html>`);
      await page.evaluate(()=>document.fonts.ready);
      const height=await page.locator("main").evaluate(el=>el.offsetHeight);
      if(height>1122) throw Error(lang+" exceeds one A4 page: "+height);
      await page.pdf({path:path.join(root,"docs","QuickStart-"+lang+".pdf"),preferCSSPageSize:true,printBackground:true});
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
