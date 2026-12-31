export interface EnvironmentConfig {
  readonly mode: string;
  readonly isDev: boolean;
  readonly isProd: boolean;
}

export const environment: EnvironmentConfig = {
  mode: import.meta.env.MODE,
  isDev: import.meta.env.DEV,
  isProd: import.meta.env.PROD,
};
