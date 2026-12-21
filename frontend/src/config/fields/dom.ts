// What a form control holds, from its input / change event.
export const valueOf = (e: Event): string => (e.target as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement).value
export const checkedOf = (e: Event): boolean => (e.target as HTMLInputElement).checked
