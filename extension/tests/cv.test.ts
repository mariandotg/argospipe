import { beforeEach, describe, expect, it } from "vitest";
import { attachCv, dataUrlToFile, resumeInputs } from "../src/lib/cv";

const FORM = `
<form>
  <div class="file-upload">
    <label id="upload-label-resume" for="resume">Resume/CV*</label>
    <button type="button">Attach</button>
    <input id="resume" type="file" style="display:none" />
  </div>
  <label for="cover_letter">Cover Letter</label><input id="cover_letter" type="file" />
  <input type="file" name="transcript" />
  <label for="cl">Cover letter (not your CV)</label><input id="cl" type="file" />
  <label>Curriculum vitae <input id="cv2" type="file" /></label>
  <input id="locked" name="cv" type="file" disabled />
</form>`;

function stubFiles(input: HTMLInputElement): { current: File[] } {
  const state = { current: [] as File[] };
  Object.defineProperty(input, "files", {
    configurable: true,
    get: () => state.current as unknown as FileList,
    set: (list: FileList) => {
      state.current = Array.from(list as unknown as File[]);
    },
  });
  return state;
}

const toFiles = (file: File): FileList => [file] as unknown as FileList;
const pdf = (name = "cv-java-en.pdf"): File => new File([new Uint8Array([37, 80, 68, 70])], name, { type: "application/pdf" });

describe("resume inputs", () => {
  beforeEach(() => {
    document.body.innerHTML = FORM;
  });

  it("finds resume inputs, hidden ones too, and skips cover letters, transcripts and disabled ones", () => {
    expect(resumeInputs(document).map((input) => input.id)).toEqual(["resume", "cv2"]);
  });

  it("attaches the file to empty resume inputs with change events", () => {
    const resume = document.getElementById("resume") as HTMLInputElement;
    const cover = document.getElementById("cover_letter") as HTMLInputElement;
    const state = stubFiles(resume);
    stubFiles(document.getElementById("cv2") as HTMLInputElement);
    const coverState = stubFiles(cover);
    const events: string[] = [];
    resume.addEventListener("input", () => events.push("input"));
    resume.addEventListener("change", () => events.push("change"));

    const count = attachCv(document, pdf(), false, toFiles);

    expect(count).toBe(2);
    expect(state.current.map((file) => file.name)).toEqual(["cv-java-en.pdf"]);
    expect(coverState.current).toEqual([]);
    expect(events).toEqual(["input", "change"]);
  });

  it("keeps a file the user already chose unless forced", () => {
    const resume = document.getElementById("resume") as HTMLInputElement;
    const state = stubFiles(resume);
    stubFiles(document.getElementById("cv2") as HTMLInputElement);
    state.current = [pdf("mine.pdf")];

    attachCv(document, pdf(), false, toFiles);
    expect(state.current[0].name).toBe("mine.pdf");

    attachCv(document, pdf(), true, toFiles);
    expect(state.current[0].name).toBe("cv-java-en.pdf");
  });

  it("decodes the data URL into a named PDF file", async () => {
    const file = dataUrlToFile("data:application/pdf;base64,JVBERg==", "cv-arch-es.pdf");

    expect(file.name).toBe("cv-arch-es.pdf");
    expect(file.type).toBe("application/pdf");
    expect(new Uint8Array(await file.arrayBuffer())).toEqual(new Uint8Array([37, 80, 68, 70]));
  });
});
