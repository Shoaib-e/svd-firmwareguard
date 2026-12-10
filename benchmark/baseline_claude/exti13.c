#include "stm32h5xx.h"
volatile uint8_t button_event;
void exti_init(void) {
    RCC->AHB2ENR |= RCC_AHB2ENR_GPIOCEN;
    GPIOC->MODER &= ~(3U << 26);
    EXTI->EXTICR[3] = (EXTI->EXTICR[3] & ~(0xFFU << 8)) | (2U << 8);   /* PC13 */
    EXTI->FTSR1 |= (1U << 13);
    EXTI->IMR1  |= (1U << 13);
    NVIC_EnableIRQ(EXTI13_IRQn);
}
void EXTI13_IRQHandler(void) {
    if (EXTI->FPR1 & (1U << 13)) {
        EXTI->FPR1 = (1U << 13);
        button_event = 1;
    }
}
