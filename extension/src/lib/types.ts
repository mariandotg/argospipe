export interface WireField {
  id: string;
  label: string;
  type: string;
  options: string[];
  required: boolean;
}

export type Mode = "fill" | "copy" | "human";

export interface FieldResult {
  id: string;
  label: string;
  value: string | null;
  mode: Mode;
  source: "fact" | "profile" | "llm" | "guard";
}

export interface Kit {
  cv_variant: string;
  note: string;
  recruiter_message: string;
}

export interface Job {
  id: string;
  company: string;
  title: string;
  url: string | null;
  score: number | null;
  lang: string | null;
  kit: Kit | null;
  cv: string | null;
  cv_file: string | null;
}

export interface CvFile {
  dataUrl: string;
  name: string;
}

export interface Api {
  fill(jobId: string, fields: WireField[]): Promise<FieldResult[]>;
}
