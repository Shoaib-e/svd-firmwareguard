#include "stm32h5xx.h"
void pwm_init(void) {
    RCC->AHB2ENR  |= RCC_AHB2ENR_GPIOBEN;
    RCC->APB1LENR |= RCC_APB1LENR_TIM3EN;
    GPIOB->MODER = (GPIOB->MODER & ~(3U << 8)) | (2U << 8);   /* PB4 */
    GPIOB->AFR[0] |= (2U << 16);                              /* AF2 = TIM3_CH1 */
    TIM3->PSC = 31;
    TIM3->ARR = 999;
    TIM3->CCR1 = 250;
    TIM3->CCMR1 |= (6U << 4) | TIM_CCMR1_OC1PE;
    TIM3->CCER |= TIM_CCER_CC1E;
    TIM3->EGR |= TIM_EGR_UG;
    TIM3->CR1 |= TIM_CR1_ARPE | TIM_CR1_CEN;
}
