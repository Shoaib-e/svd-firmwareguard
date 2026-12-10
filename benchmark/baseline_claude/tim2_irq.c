#include "stm32h5xx.h"
volatile uint8_t tick_flag;
void TIM2_Init(void) {
    RCC->APB1LENR |= RCC_APB1LENR_TIM2EN;
    TIM2->PSC = 31;            /* 32 MHz / 32 = 1 MHz */
    TIM2->ARR = 999;           /* 1 kHz */
    TIM2->DIER |= TIM_DIER_UIE;
    NVIC_EnableIRQ(TIM2_IRQn);
    TIM2->CR1 |= TIM_CR1_CEN;
}
void TIM2_IRQHandler(void) {
    if (TIM2->SR & TIM_SR_UIF) {
        TIM2->SR &= ~TIM_SR_UIF;
        tick_flag = 1;
    }
}
