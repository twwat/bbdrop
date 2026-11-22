var pics = [

{
    url: "/xcaptcha/i/01f1dcda9296/NoBOX.png",
        val: "baf26076d33b"
},

{
    url: "/xcaptcha/i/01f1dcda9296/GXvYo.png",
        val: "9dca0a43462a"
},

{
    url: "/xcaptcha/i/01f1dcda9296/Vz7AX.png",
        val: "844fbb57253c"
},

{
    url: "/xcaptcha/i/01f1dcda9296/MoGWo.png",
        val: "b60cbfe4848c"
},

{
    url: "/xcaptcha/i/01f1dcda9296/px8Ro.png",
        val: "67f9ef3ce97f"
},

{
    url: "/xcaptcha/i/01f1dcda9296/VxwRX.png",
        val: "3abe1c314fbc"
},

{
    url: "/xcaptcha/i/01f1dcda9296/pXe1X.png",
        val: "49e95c361569"
},

{
    url: "/xcaptcha/i/01f1dcda9296/lxQBz.png",
        val: "4cd8fb00acf7"
},

{
    url: "/xcaptcha/i/01f1dcda9296/8xLRo.png",
        val: "157ed5833f12"
},

{
    url: "/xcaptcha/i/01f1dcda9296/0X6lz.png",
        val: "966283c0c918"
},

{
    url: "/xcaptcha/i/01f1dcda9296/wolWz.png",
        val: "f01bd038d6ff"
},

{
    url: "/xcaptcha/i/01f1dcda9296/2x5ax.png",
        val: "ffbda325e903"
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
        src: "/xcaptcha/i/01f1dcda9296/mXkBo.png",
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
            text: '01f1dcda9296_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});