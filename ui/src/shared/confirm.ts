export interface ConfirmOptions {
  title: string;
  message: string;
  confirmText?: string;
  cancelText?: string;
  type?: 'danger' | 'warning' | 'primary';
  inputPlaceholder?: string;
  inputType?: string;
  requiredInput?: string;
}
