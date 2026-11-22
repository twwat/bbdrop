var pics = [

{
    url: "/xcaptcha/i/3e624f6ca1f0/n2kr1.png",
        val: "f620d31bf792"
},

{
    url: "/xcaptcha/i/3e624f6ca1f0/31qm1.png",
        val: "63517fb68dc8"
},

{
    url: "/xcaptcha/i/3e624f6ca1f0/vyVvy.png",
        val: "184cd48b59ed"
},

{
    url: "/xcaptcha/i/3e624f6ca1f0/N2pO1.png",
        val: "2e0ce01636df"
},

{
    url: "/xcaptcha/i/3e624f6ca1f0/eyP61.png",
        val: "ff2868876f22"
},

{
    url: "/xcaptcha/i/3e624f6ca1f0/P1e0x.png",
        val: "7a52f3e645f2"
},

{
    url: "/xcaptcha/i/3e624f6ca1f0/Xxgq2.png",
        val: "ca221788a69d"
},

{
    url: "/xcaptcha/i/3e624f6ca1f0/d1wG1.png",
        val: "dd2c565d8655"
},

]
var per_row = parseInt("4");

$(document).ready(function () {
    if (document.createStyleSheet){
        document.createStyleSheet("/xcaptcha/static/xcaptcha.css");
    }
    else {
        $("<link>", {
            rel: "stylesheet",
            href: "/xcaptcha/static/xcaptcha.css",
            type: "text/css",
            media: "screen"
        }).appendTo('head');
    }

    var box = $(".g-recaptcha");
    var divider = $("<hr>", {
        style: 'opacity:0;margin:0'
    });

    var example_box = $('<div>', {
        id: 'captcha-example',
    });
    var example_text = $('<p>', {
        html: 'Pick shapes similar to the above',
        class: 'captcha-item'
    });
    var example_pic = $('<img>', {
        src: "/xcaptcha/i/3e624f6ca1f0/KyLn1.png",
        class: 'captcha-item',
    });
    example_box.append(example_pic);
    example_box.append(example_text);
    box.append(example_box);


    pics.forEach(function (pic, num) {
        var form_row = $('<div>', {
            class: 'form-row captcha-item',
            id: 'captcha-block'  + num,
            style: 'display:inline-block',
        });
        var label = $('<label>', {
            for: 'captcha-pic' + num,
            class: 'captcha-item',
        });
        var img = $('<img>', {
            src: pic.url,
            class: 'captcha-item',
        });
        var checkbox = $('<input>', {
            type: 'checkbox',
            id: 'captcha-pic' + num,
            name: 'answer[]',
            value: pic.val,
            class: 'captcha-item',
        });
        checkbox.css('display', 'none');

        form_row.append(checkbox);
        label.append(img);
        form_row.append(label);
        box.append(form_row);

        if ((num+1) % per_row == 0 ) {
            box.append(divider.clone());
        }
    });

    $('<button>', {
        type: 'button',
        id: 'captcha-submit',
        html: 'Submit',
        class: 'btn btn-light captcha-item',
    }).appendTo(box);

    $('#captcha-submit,#submit_btn,#loginbtn').click(function (e) {
        e.preventDefault();
        var answer = [];
        $('input[id^="captcha-pic"]').each(function () {
            if ($(this).prop('checked')) {
                answer.push($(this).val())
            }
        });
        $('#g-recaptcha-response').remove();
        $('<textarea>', {
            name: 'g-recaptcha-response',
            id: 'g-recaptcha-response',
            text: '3e624f6ca1f0_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});