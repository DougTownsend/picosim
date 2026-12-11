@ Title: Say hello
@ About: Prints "Hi!" in the serial console, one letter at a time.
@ Level: 1
@ Topics: Instructions; Serial console; Writing programs
@ What to watch
@   Press Step instruction (S or F10) one line at a time. Before each
@   putchar, R0 holds a letter's ASCII code: 72 (0x48) is 'H', 105 (0x69)
@   is 'i', 33 (0x21) is '!'. Each code turns yellow when it changes.
@   Press Run (Space or F5) to let it go by itself. Reload starts again.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Make it print Hey! instead of Hi! (one more letter, so one more movs and bl).
@ Expect: output "Hey!\n"

        .syntax unified
        .cpu cortex-m0plus
        .thumb

main:
        push    {r7, lr}        @ save the address main returns to, for the end

        movs    r0, #'H'        @ R0 = the letter H (ASCII code 0x48)
        bl      putchar         @ print the letter in R0
        movs    r0, #'i'
        bl      putchar
        movs    r0, #'!'
        bl      putchar
        movs    r0, #10         @ 10 is the "new line" character
        bl      putchar

        movs    r0, #0
        pop     {r7, pc}        @ return: the program is finished
